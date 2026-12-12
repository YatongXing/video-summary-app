"""Explicit new-instance bootstrap. Never imports .env or touches legacy resources."""
import argparse
import json
import os
import re
from app import control_plane, object_store
from pathlib import Path
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row


def _validate_dsn_and_root(*, require_new_instance_flag: bool, require_empty_root: bool):
    if os.getenv('MAINTENANCE_GATE_REQUIRED') != 'true':
        raise ValueError('NEW_INSTANCE_AND_GATE_REQUIRED')
    if require_new_instance_flag and (os.getenv('VSA_NEW_INSTANCE') != 'true' and os.getenv('WP07_NEW_INSTANCE') != 'true'):
        raise ValueError('NEW_INSTANCE_AND_GATE_REQUIRED')
    if os.getenv('MODEL_CALLS_ENABLED','false') != 'false':
        raise ValueError('OFFLINE_REQUIRED')
    dsns=[os.environ[k] for k in ('INITIAL_DATABASE_URL','MAINTENANCE_DATABASE_URL','RUNTIME_DATABASE_URL')]
    parts=[conninfo_to_dict(x) for x in dsns]
    if len({(x.get('host'),x.get('port','5432'),x.get('dbname')) for x in parts}) != 1:
        raise ValueError('DATABASE_IDENTITY_MISMATCH')
    names=[x.get('user','') for x in parts]
    if len(set(names)) != 3 or not all(re.fullmatch('[a-z][a-z0-9_]{0,62}',n) for n in names):
        raise ValueError('THREE_DISTINCT_ROLES_REQUIRED')
    if any(not x.get('password') for x in parts):raise ValueError('EXPLICIT_SECRETS_REQUIRED')
    if len({x['password'] for x in parts}) != 3:
        raise ValueError('THREE_DISTINCT_SECRETS_REQUIRED')
    root=Path(os.environ['DELETION_JOURNAL_DIR'])
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():raise ValueError('CONTROL_DIRECTORY_REQUIRED')
    if require_empty_root and list(root.iterdir()):raise ValueError('NEW_EMPTY_CONTROL_REQUIRED')
    return dsns,parts,root


def configuration():
    return _validate_dsn_and_root(require_new_instance_flag=True, require_empty_root=True)


def _bootstrap_configuration():
    return _validate_dsn_and_root(require_new_instance_flag=False, require_empty_root=False)


def _grant_runtime_privileges(connection, runtime: str) -> None:
    connection.execute(sql.SQL('GRANT USAGE ON SCHEMA public TO {}').format(sql.Identifier(runtime)))
    connection.execute(sql.SQL('GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA public TO {}').format(sql.Identifier(runtime)))
    connection.execute(sql.SQL('GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA public TO {}').format(sql.Identifier(runtime)))
    for table in ('schema_migrations','task_consents','support_requests'):
        connection.execute(sql.SQL('REVOKE ALL ON {} FROM {}').format(sql.Identifier(table),sql.Identifier(runtime)))
    connection.execute(sql.SQL('GRANT DELETE,SELECT(task_id,user_id) ON task_consents TO {}').format(sql.Identifier(runtime)))
    connection.execute(sql.SQL('GRANT DELETE,SELECT(task_id,user_id,closed_at),UPDATE(closed_at,close_reason) ON support_requests TO {}').format(sql.Identifier(runtime)))


def _verify_runtime_role(runtime_dsn: str, runtime: str) -> None:
    with psycopg.connect(runtime_dsn) as c:
        if c.execute('SELECT current_user').fetchone()[0] != runtime:raise ValueError('RUNTIME_IDENTITY_MISMATCH')
        if c.execute("SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()[0]:raise ValueError('UNSAFE_RUNTIME_ROLE')


def initialize():
    dsns,parts,root=configuration()
    init,maint,runtime=[x['user'] for x in parts]
    with psycopg.connect(dsns[0]) as c:
        existing=c.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname NOT LIKE 'pg_%' AND n.nspname<>'information_schema' AND c.relkind IN ('r','p','v','m','S','f')").fetchone()[0]
        if existing:raise ValueError('NEW_EMPTY_DATABASE_REQUIRED')
        if c.execute('SELECT 1 FROM pg_roles WHERE rolname IN (%s,%s)',(maint,runtime)).fetchone():raise ValueError('NEW_ROLES_REQUIRED')
        object_store.create_new_bucket()
        for p in parts[1:]:
            c.execute(sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS').format(sql.Identifier(p['user']),sql.Literal(p['password'])))
        database=c.execute('SELECT current_database()').fetchone()[0]
        c.execute(sql.SQL('ALTER DATABASE {} OWNER TO {}').format(sql.Identifier(database),sql.Identifier(maint)))
        c.execute(sql.SQL('ALTER SCHEMA public OWNER TO {}').format(sql.Identifier(maint)))
        c.execute('REVOKE CREATE ON SCHEMA public FROM PUBLIC')
        c.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(database),sql.Identifier(runtime)))
    from app.migrate import run_migrations
    with psycopg.connect(dsns[1]) as c:applied=run_migrations(c)
    with psycopg.connect(dsns[1]) as c:
        _grant_runtime_privileges(c, runtime)
    # Reconnect maintenance and runtime independently before establishing controls.
    _verify_runtime_role(dsns[2], runtime)
    old=os.environ.get('DATABASE_URL');os.environ['DATABASE_URL']=dsns[1]
    try:
        from app.deletion_control import initialize as journal_initialize
        journal_initialize()
        identity=json.loads((root/'identity.json').read_text())
        runtime_path=root/'runtime';runtime_path.mkdir(mode=0o700)
        control_plane.atomic_write_json(runtime_path/'producer-ready',identity)
        from app.maintenance import set_state
        with psycopg.connect(dsns[1],row_factory=dict_row) as c:set_state('CLOSED',connection=c)
    finally:
        if old is None:os.environ.pop('DATABASE_URL',None)
        else:os.environ['DATABASE_URL']=old
    return {'initialized':True,'migrations':applied,'roles':{'initial':init,'maintenance':maint,'runtime':runtime},'maintenance':'CLOSED','old_authorizations':'NOT_APPLICABLE_NEW_INSTANCE'}


def bootstrap():
    """Idempotently initialize or verify an instance and ensure maintenance gate readiness."""
    dsns,parts,root=_bootstrap_configuration()
    init,maint,runtime=[x['user'] for x in parts]
    with psycopg.connect(dsns[0]) as c:
        existing=c.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname NOT LIKE 'pg_%' AND n.nspname<>'information_schema' AND c.relkind IN ('r','p','v','m','S','f')").fetchone()[0]
        role_rows=c.execute('SELECT rolname FROM pg_roles WHERE rolname IN (%s,%s)',(maint,runtime)).fetchall()
        roles_exist={r[0] for r in role_rows}

    identity_file=root/'identity.json'
    is_fresh=(existing==0 and not roles_exist and not identity_file.exists())
    is_existing=(existing>0 and roles_exist=={maint,runtime} and identity_file.is_file())
    if not is_fresh and not is_existing:
        raise ValueError('INCONSISTENT_INSTANCE_STATE')

    object_store.ensure_bucket()
    if is_fresh:
        with psycopg.connect(dsns[0]) as c:
            for p in parts[1:]:
                c.execute(sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS').format(sql.Identifier(p['user']),sql.Literal(p['password'])))
            database=c.execute('SELECT current_database()').fetchone()[0]
            c.execute(sql.SQL('ALTER DATABASE {} OWNER TO {}').format(sql.Identifier(database),sql.Identifier(maint)))
            c.execute(sql.SQL('ALTER SCHEMA public OWNER TO {}').format(sql.Identifier(maint)))
            c.execute('REVOKE CREATE ON SCHEMA public FROM PUBLIC')
            c.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(database),sql.Identifier(runtime)))

    from app.migrate import run_migrations
    with psycopg.connect(dsns[1]) as c:
        applied=run_migrations(c)
    with psycopg.connect(dsns[1]) as c:
        _grant_runtime_privileges(c, runtime)
    _verify_runtime_role(dsns[2], runtime)

    old=os.environ.get('DATABASE_URL');os.environ['DATABASE_URL']=dsns[1]
    try:
        from app.deletion_control import initialize as journal_initialize
        from app.maintenance import read_state, set_state
        if is_fresh:
            journal_initialize()
        identity=control_plane.read_json_nosymlink(identity_file, error_cls=ValueError, error_message='IDENTITY_UNAVAILABLE')
        runtime_path=root/'runtime'
        if runtime_path.is_symlink():
            raise ValueError('CONTROL_DIRECTORY_REQUIRED')
        runtime_path.mkdir(exist_ok=True,mode=0o700)
        control_plane.atomic_write_json(runtime_path/'producer-ready',identity)
        with psycopg.connect(dsns[1],row_factory=dict_row) as c:
            db_row=c.execute('SELECT deployment_id FROM deletion_control_state WHERE singleton').fetchone()
            if not db_row or identity!={'deployment_id':str(db_row['deployment_id'])}:
                raise ValueError('IDENTITY_MISMATCH')
            gate_file=runtime_path/'maintenance.json'
            if gate_file.exists():
                state=read_state(c)
            else:
                set_state('CLOSED',connection=c)
                c.commit()
                state=set_state('OPEN',connection=c)
    finally:
        if old is None:os.environ.pop('DATABASE_URL',None)
        else:os.environ['DATABASE_URL']=old
    return {'status':'initialized' if is_fresh else 'ready','migrations':applied,'roles':{'initial':init,'maintenance':maint,'runtime':runtime},'maintenance':state['state']}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('command',choices=['initialize','bootstrap']);args=p.parse_args()
    try:
        result=initialize() if args.command=='initialize' else bootstrap()
        print(json.dumps(result));return 0
    except Exception:print('{"error":"INITIALIZATION_FAILED_CLOSED"}');return 2

if __name__=='__main__':raise SystemExit(main())
