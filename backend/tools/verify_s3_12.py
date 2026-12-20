"""Test real Web/API and mocked Qwen or DeepSeek transports in a disposable project."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, ProxyHandler
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[2]
WORKER = """
from email import policy
from email.parser import BytesParser
import json
import os
import time
from unittest.mock import patch

from app import asr_adapter
from app.dashscope_transport import CHAT_COMPLETIONS_PATH
from app.model_selection import DEEPSEEK_MODEL, QWEN_MODEL
from app.worker import main
import test_asr_adapter
from test_asr_adapter import JOB, MockAsrTransport, Reply, UPLOAD_HOST
from test_openai_compat_adapter import StreamReply, summary_stream

test_asr_adapter.KEY = os.getenv('DASHSCOPE_API_KEY', 'sk-ws-synthetic-fixture')


class SyntheticTransport(MockAsrTransport):
    integration = True
    expected_model = DEEPSEEK_MODEL if os.getenv('DEEPSEEK_ENABLED') == 'true' else QWEN_MODEL

    def request(self, method, path, body, headers):
        if self.host == UPLOAD_HOST:
            assert method == 'POST' and path == '/' and set(headers) == {'Content-Type', 'Content-Length'}
            chunks = list(body)
            assert len(chunks) > 2 and all(len(chunk) <= 65536 for chunk in chunks)
            contents = b''.join(chunks)
            assert int(headers['Content-Length']) == len(contents)
            message = BytesParser(policy=policy.default).parsebytes(
                ('Content-Type: ' + headers['Content-Type'] + '\\r\\n\\r\\n').encode() + contents)
            parts = list(message.iter_parts())
            fields = {part.get_param('name', header='Content-Disposition'): part.get_payload(decode=True).decode()
                      for part in parts[:-1]}
            assert fields['OSSAccessKeyId'] == 'synthetic-upload-id' and fields['Signature'] == 'synthetic-signature'
            assert fields['x-oss-object-acl'] == 'private' and fields['x-oss-forbid-overwrite'] == 'true'
            assert fields['success_action_status'] == '200'
            assert parts[-1].get_param('name', header='Content-Disposition') == 'file'
            audio = parts[-1].get_payload(decode=True)
            assert parts[-1].get_content_type() == 'audio/mp4' and audio[4:8] == b'ftyp'
            type(self).uploaded = 'oss://' + fields['key']
            print('S312_TEMP_AUDIO_VALIDATED', flush=True)
            self.reply = Reply({})
            return
        if method == 'POST' and path == CHAT_COMPLETIONS_PATH:
            assert headers['Authorization'] == 'Bearer ' + test_asr_adapter.KEY
            assert headers['Accept'] == 'text/event-stream'
            assert 'X-DashScope-OssResourceResolve' not in headers
            data = json.loads(body)
            assert data['model'] == self.expected_model
            assert data['stream'] is True and data['stream_options'] == {'include_usage': True}
            self.reply = StreamReply(b''.join(summary_stream(model=self.expected_model)))
            return
        if method == 'GET' and path == '/api/v1/tasks/' + JOB and type(self).submissions == 2:
            time.sleep(7)
        super().request(method, path, body, headers)
        if method == 'POST' and path == asr_adapter.ASR_PATH:
            print(f'S312_MOCK_VALIDATED {type(self).submissions}', flush=True)
        elif method == 'POST' and path == '/api/v1/tasks/' + JOB + '/cancel':
            print('S312_ASR_CANCELLED', flush=True)


with patch('app.http_transport.http.client.HTTPSConnection', SyntheticTransport):
    raise SystemExit(main())
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--docker-context', default='desktop-linux')
    parser.add_argument('--api-image', default='video-summary-app-backend:local')
    parser.add_argument('--worker-image', default='video-summary-app-backend:local')
    parser.add_argument('--web-image', default='video-summary-app-web:local')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--cloud', action='store_true', help='Deprecated alias; Qwen always uses temporary OSS')
    modes.add_argument('--deepseek', action='store_true', help='Exercise synthetic ASR and DeepSeek')
    parser.add_argument('--stage-c-source', action='store_true', help='Verify the full 001–014 frozen ledger')
    args = parser.parse_args()
    environment = {
        k: v for k, v in os.environ.items()
        if k != 'SUPPORT_EMAIL' and not k.startswith(('VSA_', 'APP_PORT', 'COMPOSE_', 'DOCKER_'))
    }
    environment['COMPOSE_DISABLE_ENV_FILE'] = '1'
    docker = ['docker', '--context', args.docker_context]
    project = 'vsa-e2e-' + uuid4().hex[:10]
    fixture_image = 'vsa-e2e-fixture:' + project.removeprefix('vsa-e2e-')

    def run(command, *, stdin=None, timeout=120, binary=False):
        result = subprocess.run(docker + command, input=stdin, cwd=ROOT, env=environment,
                                encoding=None if binary else 'utf-8', errors=None if binary else 'replace',
                                capture_output=True, timeout=timeout)
        if result.returncode:
            error = result.stderr.decode('utf-8', errors='replace') if binary else result.stderr
            raise RuntimeError(f'Docker {command[0]} returned {result.returncode}: {error[-1800:]}')
        return result.stdout if binary else result.stdout.strip()

    ids = {name: run(['image', 'inspect', '--format', '{{.Id}}', tag])
           for name, tag in (('api', args.api_image), ('worker', args.worker_image), ('web', args.web_image))}
    video = run(['run', '--rm', '--network', 'none', '--pull', 'never', '--entrypoint', 'ffmpeg', args.worker_image,
                 '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=320x240:r=10',
                 '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=44100', '-t', '8', '-c:v', 'libx264',
                 '-threads:v', '1', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-movflags', '+frag_keyframe+empty_moov',
                 '-f', 'mp4', 'pipe:1'], binary=True)

    def resources(kind):
        command = {'container': ['ps', '-aq'], 'volume': ['volume', 'ls', '-q'],
                   'network': ['network', 'ls', '-q']}[kind]
        return run(command + ['--filter', f'label=com.docker.compose.project={project}']).splitlines()

    def validate_owned():
        for kind in ('container', 'volume', 'network'):
            for name in resources(kind):
                label = ('{{index .Config.Labels "vsa.synthetic_only"}}' if kind == 'container'
                         else '{{index .Labels "vsa.synthetic_only"}}')
                assert run([kind, 'inspect', '--format', label, name]) == 'true', (kind, name)

    def sql(query):
        return run(['exec', project+'-db-1', 'psql', '-X', '-U', 'vsa_init', '-d', 's312_test',
                    '-At', '-v', 'ON_ERROR_STOP=1', '-c', query])

    frozen = json.loads((ROOT/'docs/baseline/cr-wp07a-fingerprints.json').read_text(encoding='utf-8'))
    approved = {
        Path(path).name: digest
        for path, digest in frozen['protected_approved_frontend_and_sql_sha256'].items()
        if path.startswith('backend/app/migrations/')
    }
    migrations = sorted((ROOT/'backend/app/migrations').glob('[0-9][0-9][0-9]_*.sql'))
    assert len(approved) == 11
    if args.stage_c_source:
        candidate = json.loads((ROOT/'docs/baseline/stage-c-014-fingerprints.json').read_text(encoding='utf-8'))
        approved = candidate['migrations']
    else:
        extension = '012_task_model_selection.sql'
        approved[extension] = hashlib.sha256((ROOT/'backend/app/migrations'/extension).read_bytes()).hexdigest()
    actual = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in migrations
              if path.name in approved}
    assert actual == approved

    assert not any(resources(kind) for kind in ('container', 'volume', 'network'))
    with tempfile.TemporaryDirectory(prefix='vsa-e2e-') as temporary:
        tmp = Path(temporary)
        sample = tmp/'sample.mp4'
        sample.write_bytes(video)
        fixtures = tmp/'fixtures'
        fixtures.mkdir()
        for file in ('test_openai_compat_adapter.py', 'test_asr_adapter.py'):
            shutil.copyfile(ROOT/'backend/tests'/file, fixtures/file)
        (fixtures/'worker.py').write_text(WORKER, encoding='utf-8')
        run(['build', '--pull=false', '--network', 'none', '-t', fixture_image, '-f', '-', str(fixtures)],
            stdin=f'FROM {args.worker_image}\nCOPY test_openai_compat_adapter.py test_asr_adapter.py worker.py /srv/\n')
        try:
            run(['run', '--rm', '--network', 'none', '--pull', 'never', fixture_image,
                 'python', '-m', 'unittest', '-q', 'test_openai_compat_adapter', 'test_asr_adapter'])
            with socket.socket() as listener:
                listener.bind(('127.0.0.1', 0))
                port = listener.getsockname()[1]
            config = {
                'VSA_SYNTHETIC_ONLY': 'true',
                'VSA_DB_NAME': 's312_test',
                'APP_PORT': str(port),
                'VSA_API_IMAGE': args.api_image,
                'VSA_WORKER_IMAGE': args.worker_image,
                'VSA_WEB_IMAGE': args.web_image,
                'VSA_PULL_POLICY': 'never',
                'VSA_DB_INIT_PASSWORD': uuid4().hex,
                'VSA_DB_MAINT_PASSWORD': uuid4().hex,
                'VSA_DB_RUNTIME_PASSWORD': uuid4().hex,
                'VSA_OBJECT_ACCESS_KEY': 'fixture' + uuid4().hex[:13],
                'VSA_OBJECT_SECRET_KEY': uuid4().hex,
                'BILIBILI_IMPORT_ENABLED': 'false',
                'SUPPORT_EMAIL': 'feedback+s312@example.invalid',
            }
            (tmp/'test.env').write_text(''.join(f'{k}={v}\n' for k, v in config.items()), encoding='ascii')
            (tmp/'test.yaml').write_text(f"""services:
  api:
    depends_on: !override
      db:
        condition: service_healthy
      object-store:
        condition: service_healthy
    volumes: !override
      - deletion-control:/control/journal
      - input-staging:/control/staging
      - processing-work:/control/processing
    environment:
      DASHSCOPE_API_KEY_CONFIGURED: "true"
      DEEPSEEK_ENABLED: "{'true' if args.deepseek else 'false'}"
  worker:
    image: {fixture_image}
    command: ["python", "/srv/worker.py"]
    depends_on: !override
      db:
        condition: service_healthy
      object-store:
        condition: service_healthy
    environment:
      WORKER_PROCESSOR_MODE: qwen
      MODEL_CALLS_ENABLED: "true"
      DEEPSEEK_ENABLED: "{'true' if args.deepseek else 'false'}"
      DASHSCOPE_API_KEY: sk-ws-synthetic-fixture
      S3_11_FIXTURE_SHA256: {hashlib.sha256(video).hexdigest()}
      S3_11_FIXTURE_CLOUD: "{'1' if args.cloud else ''}"
  web:
    networks: !override [private, web_ingress]
networks:
  private:
    internal: true
  web_ingress:
    labels:
      vsa.synthetic_only: "true"
""", encoding='ascii')
            compose = ['compose', '--project-name', project, '--env-file', str(tmp/'test.env'),
                       '-f', str(ROOT/'docker-compose.yml'), '-f', str(tmp/'test.yaml')]
            try:
                run(compose+['up', '-d', '--no-build', '--pull', 'never', '--wait', '--wait-timeout', '60', 'db', 'object-store'])
                assert run(['network', 'inspect', '--format', '{{.Internal}}', project+'_private']) == 'true'
                run(compose+['run', '--rm', '--no-deps', '--pull', 'never', 'volume-init'])
                run(compose+['--profile', 'initialize', 'run', '--rm', '--no-deps', '--pull', 'never', 'initialize'])
                ledger = sql("SELECT version, sha256 FROM schema_migrations ORDER BY version")
                actual_ledger = {row.split('|', 1)[0]: row.split('|', 1)[1] for row in ledger.splitlines()}
                assert {k: v for k, v in actual_ledger.items() if k in approved} == approved
                assert sql("""SELECT NOT (
                    rolsuper OR rolcreatedb OR rolcreaterole OR rolbypassrls
                    OR has_schema_privilege(rolname, 'public', 'CREATE')
                    OR has_table_privilege(rolname, 'schema_migrations', 'SELECT,INSERT,UPDATE,DELETE')
                    OR has_column_privilege(rolname, 'support_requests', 'scope', 'SELECT')
                ) FROM pg_roles WHERE rolname = 'vsa_runtime'""") == 't'
                run(compose+['up', '-d', '--no-build', '--pull', 'never', '--no-deps', 'api', 'worker', 'web'])
                validate_owned()
                assert len(resources('volume')) == 5
                volume_names = {
                    'api': {'deletion-control', 'input-staging', 'processing-work'},
                    'worker': {'deletion-control', 'input-staging', 'processing-work'},
                    'db': {'postgres-data'}, 'object-store': {'object-data'}, 'web': set(),
                }
                for service in ('api', 'worker', 'db', 'object-store', 'web'):
                    ports = run(['inspect', '--format', '{{json .HostConfig.PortBindings}}', f'{project}-{service}-1'])
                    assert json.loads(ports) == ({'8080/tcp': [{'HostIp': '127.0.0.1', 'HostPort': str(port)}]} if service == 'web' else {})
                    networks = run(['inspect', '--format', '{{json .NetworkSettings.Networks}}', f'{project}-{service}-1'])
                    expected = {project+'_private', project+'_web_ingress'} if service == 'web' else {project+'_private'}
                    assert set(json.loads(networks)) == expected
                    container = f'{project}-{service}-1'
                    mounts = json.loads(run(['inspect', '--format', '{{json .Mounts}}', container]))
                    assert all(mount['Type'] == 'volume' for mount in mounts)
                    assert {mount['Name'] for mount in mounts} == {f'{project}_{name}' for name in volume_names[service]}
                    if service in ('api', 'worker', 'web'):
                        assert run(['exec', container, 'id', '-u']) == '10001'
                gate = compose+['--profile', 'maintenance', 'run', '--rm', '--no-deps', '--pull', 'never',
                                'maintenance', 'python', '-m', 'app.maintenance']
                origin = f'http://127.0.0.1:{port}'
                opener = build_opener(ProxyHandler({}))

                def wait_http(path, expected):
                    for _ in range(40):
                        try:
                            with opener.open(origin + path, timeout=2) as response:
                                status = response.status
                        except HTTPError as error:
                            status = error.code
                            error.close()
                        except URLError:
                            status = None
                        if status == expected:
                            return
                        time.sleep(.5)
                    raise RuntimeError(f'Expected HTTP {expected} for {path}; received {status}')

                assert json.loads(run(gate+['status']))['state'] == 'CLOSED'
                wait_http('/api/health/live', 200)
                wait_http('/api/health/ready', 503)
                wait_http('/api/auth/me', 503)
                assert json.loads(run(gate+['open']))['state'] == 'OPEN'
                wait_http('/api/health/ready', 200)
                browser = subprocess.run(
                    ['node', str(ROOT/'frontend/tests/s312-real.mjs'), origin, str(sample), project, args.docker_context],
                    cwd=ROOT, env=dict(environment, S312_FIXTURE_MODE='deepseek' if args.deepseek else 'oss' if args.cloud else 'inline'),
                    text=True, encoding='utf-8', errors='replace',
                    capture_output=True, timeout=160,
                )
                if browser.returncode:
                    states = sql("SELECT status,failure_category,failure_code FROM tasks ORDER BY submitted_at")
                    phases = sql("SELECT status,deepseek_phase FROM model_calls ORDER BY created_at")
                    worker_log = run(['logs', project+'-worker-1'])[-1500:]
                    raise RuntimeError(f'Browser failed: {browser.stderr[-2500:]}\n'
                                       f'Synthetic tasks: {states}\nModel phases: {phases}\nWorker: {worker_log}')
                evidence = json.loads(browser.stdout)
                for _ in range(100):
                    if sql("SELECT count(*) FROM cleanup_jobs WHERE status='COMPLETED'") == '2':
                        break
                    time.sleep(.4)
                else:
                    raise AssertionError('Two deletion jobs did not complete')
                assert sql("SELECT count(*) FROM media_assets WHERE cleanup_state <> 'DELETED'") == '0'
                assert sql('SELECT count(*) FROM model_calls') == '0'
                assert sql('SELECT count(*) FROM task_results') == '0'
                bucket_check = "from app import object_store as s; assert s.client().list_objects_v2(Bucket=s.bucket())['KeyCount']==0"
                run(['exec', project+'-api-1', 'python', '-c', bucket_check])
                log = run(['logs', project+'-worker-1'])
                assert [line for line in log.splitlines() if line.startswith('S312_MOCK_VALIDATED ')] == [
                    'S312_MOCK_VALIDATED 1', 'S312_MOCK_VALIDATED 2']
                if args.deepseek:
                    assert 'S312_ASR_CANCELLED' in log
                    assert log.splitlines().count('S312_TEMP_AUDIO_VALIDATED') == 2
                    assert sql("SELECT count(*) FROM media_assets WHERE asset_kind='ASR_AUDIO_TRANSFER'") == '0'
                    evidence.update(temporary_asr_uploads=2, provider_expiry=True, fake_remote_deletion_records=0)
                evidence.update({'project': project, 'images': ids, 'migrations': len(actual_ledger), 'isolated_network': True,
                                 'migration_ledger_matches_frozen': True, 'database_permissions': True,
                                 'closed_gate_verified': True, 'non_root_app_services': True,
                                 'paid_requests': 0, 'temp_oss_fixture': True, 'physical_cleanup': 2,
                                 'validated_mock_requests': 2})
            finally:
                validate_owned()
                run(compose+['down', '--volumes', '--remove-orphans'])
            assert not any(resources(kind) for kind in ('container', 'volume', 'network'))
            evidence['test_resources_removed'] = True
            print(json.dumps(evidence), flush=True)
        finally:
            run(['image', 'rm', fixture_image])


if __name__ == '__main__':
    main()
