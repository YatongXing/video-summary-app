"""Acceptance tests for SaaS registration username, account settings, theme preference, and hard deletion."""

import asyncio
import json
import os
from uuid import uuid4

import httpx
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest

PASSWORD = "Only-for-tests-93!"
NEW_PASSWORD = "Updated-password-94!"
ORIGIN = "http://127.0.0.1:8000"


@pytest.fixture
def account_db(monkeypatch):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to a disposable *_test database")
    if not conninfo_to_dict(url).get("dbname", "").endswith("_test"):
        pytest.fail("Account tests require a *_test database")
    schema = "account_test_" + uuid4().hex
    with psycopg.connect(url, autocommit=True) as control:
        control.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        scoped = make_conninfo(url, options=f"-csearch_path={schema}")
        monkeypatch.setenv("DATABASE_URL", scoped)
        from app.migrate import run_migrations
        try:
            with psycopg.connect(scoped, autocommit=True) as connection:
                run_migrations(connection)
                yield connection
        finally:
            control.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def client(source="127.0.0.1"):
    from app.main import app
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(source, 12345)),
        base_url=ORIGIN,
        headers={"Origin": ORIGIN},
    )


async def register_and_auth(c, email="alice@example.invalid", username=None):
    payload = {"email": email, "password": PASSWORD}
    if username is not None:
        payload["username"] = username
    response = await c.post("/auth/register", json=payload)
    assert response.status_code == 201, response.text
    body = response.json()
    return body["user"], body["csrf_token"]


def test_registration_username_defaults_and_custom(account_db):
    async def scenario():
        async with client("127.0.0.11") as c1, client("127.0.0.12") as c2:
            user1, _ = await register_and_auth(c1, "Alice.Smith@example.invalid")
            assert user1["username"] == "alice.smith"
            assert user1["theme_preference"] == "system"
            assert user1["language_preference"] == "zh"
            me1 = await c1.get("/auth/me")
            assert me1.status_code == 200
            assert me1.json()["user"]["username"] == "alice.smith"
            assert me1.json()["user"]["language_preference"] == "zh"

            user2, _ = await register_and_auth(c2, "bob@example.invalid", username="  林小华  ")
            assert user2["username"] == "林小华"

            # Blank whitespace falls back to email prefix; overlong username is rejected; language preference can be inherited on registration.
            async with client("127.0.0.13") as c3:
                user3, _ = await register_and_auth(c3, "charlie@example.invalid", username="   ")
                assert user3["username"] == "charlie"
                reg_en = await c3.post(
                    "/auth/register",
                    json={"email": "erin@example.invalid", "password": PASSWORD, "language_preference": "en"},
                )
                assert reg_en.status_code == 201, reg_en.text
                assert reg_en.json()["user"]["language_preference"] == "en"
                bad_lang = await c3.post(
                    "/auth/register",
                    json={"email": "frank@example.invalid", "password": PASSWORD, "language_preference": "fr"},
                )
                assert bad_lang.status_code == 422
                bad = await c3.post(
                    "/auth/register",
                    json={"email": "dave@example.invalid", "password": PASSWORD, "username": "x" * 33},
                )
                assert bad.status_code == 422
    asyncio.run(scenario())


def test_017_backfills_existing_users(account_db):
    uid = account_db.execute(
        "INSERT INTO users(email_normalized, password_hash) VALUES (%s, %s) RETURNING id",
        ("legacy_user@example.invalid", "synthetic-hash"),
    ).fetchone()[0]
    row = account_db.execute("SELECT username, theme_preference, language_preference FROM users WHERE id=%s", (uid,)).fetchone()
    assert row == ("legacy_user", "system", "zh")


def test_account_username_email_password_and_theme_updates(account_db):
    async def scenario():
        async with client("127.0.0.21") as c1, client("127.0.0.22") as c2:
            user, csrf1 = await register_and_auth(c1, "user@example.invalid", username="Initial")
            # Second session on another device
            login2 = await c2.post("/auth/login", json={"email": "user@example.invalid", "password": PASSWORD})
            assert login2.status_code == 200

            # 1. Update username without password
            r_name = await c1.patch(
                "/account/username",
                json={"username": "  新昵称  "},
                headers={"X-CSRF-Token": csrf1},
            )
            assert r_name.status_code == 200, r_name.text
            assert r_name.json()["user"]["username"] == "新昵称"

            # 2. Update email requires current password and detects conflicts
            async with client("127.0.0.23") as c_other:
                await register_and_auth(c_other, "taken@example.invalid")
            r_bad_pw = await c1.patch(
                "/account/email",
                json={"current_password": "wrong-password", "email": "new@example.invalid"},
                headers={"X-CSRF-Token": csrf1},
            )
            assert r_bad_pw.status_code == 401
            r_conflict = await c1.patch(
                "/account/email",
                json={"current_password": PASSWORD, "email": "taken@example.invalid"},
                headers={"X-CSRF-Token": csrf1},
            )
            assert r_conflict.status_code == 409
            r_email = await c1.patch(
                "/account/email",
                json={"current_password": PASSWORD, "email": "Updated@example.invalid"},
                headers={"X-CSRF-Token": csrf1},
            )
            assert r_email.status_code == 200, r_email.text
            assert r_email.json()["user"]["email"] == "updated@example.invalid"

            # Current session still works; old email cannot log in; new email can log in
            assert (await c1.get("/auth/me")).status_code == 200
            assert (await c1.post("/auth/login", json={"email": "user@example.invalid", "password": PASSWORD})).status_code == 401

            # 3. Update theme and language preferences (individually, together, and validation)
            r_empty_pref = await c1.patch(
                "/account/preferences",
                json={},
                headers={"X-CSRF-Token": csrf1},
            )
            assert r_empty_pref.status_code == 422
            r_bad_lang = await c1.patch(
                "/account/preferences",
                json={"language_preference": "jp"},
                headers={"X-CSRF-Token": csrf1},
            )
            assert r_bad_lang.status_code == 422
            r_theme = await c1.patch(
                "/account/preferences",
                json={"theme_preference": "black"},
                headers={"X-CSRF-Token": csrf1},
            )
            assert r_theme.status_code == 200
            assert r_theme.json()["user"]["theme_preference"] == "black"
            assert r_theme.json()["user"]["language_preference"] == "zh"
            r_lang = await c1.patch(
                "/account/preferences",
                json={"language_preference": "en"},
                headers={"X-CSRF-Token": csrf1},
            )
            assert r_lang.status_code == 200
            assert r_lang.json()["user"]["theme_preference"] == "black"
            assert r_lang.json()["user"]["language_preference"] == "en"
            r_both = await c1.patch(
                "/account/preferences",
                json={"theme_preference": "gray", "language_preference": "en"},
                headers={"X-CSRF-Token": csrf1},
            )
            assert r_both.status_code == 200
            assert r_both.json()["user"]["theme_preference"] == "gray"
            assert r_both.json()["user"]["language_preference"] == "en"

            # 4. Update password keeps c1 session alive and revokes c2 session
            r_pw_bad = await c1.patch(
                "/account/password",
                json={"current_password": "wrong-password", "new_password": NEW_PASSWORD},
                headers={"X-CSRF-Token": csrf1},
            )
            assert r_pw_bad.status_code == 401
            r_pw = await c1.patch(
                "/account/password",
                json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
                headers={"X-CSRF-Token": csrf1},
            )
            assert r_pw.status_code == 204
            assert (await c1.get("/auth/me")).status_code == 200
            assert (await c2.get("/auth/me")).status_code == 401

            # Old password fails; new email + new password succeeds and preserves username & theme
            async with client("127.0.0.24") as c3:
                assert (await c3.post("/auth/login", json={"email": "updated@example.invalid", "password": PASSWORD})).status_code == 401
                ok = await c3.post("/auth/login", json={"email": "updated@example.invalid", "password": NEW_PASSWORD})
                assert ok.status_code == 200
                logged_user = ok.json()["user"]
                assert logged_user["username"] == "新昵称"
                assert logged_user["theme_preference"] == "gray"
                assert logged_user["language_preference"] == "en"
                assert logged_user["id"] == user["id"]
    asyncio.run(scenario())


def test_delete_account_hard_deletes_all_traces_and_enforces_guards(account_db, monkeypatch, tmp_path):
    from app import object_store

    deleted_s3_keys = []
    monkeypatch.setattr(object_store, "delete_original", lambda key: deleted_s3_keys.append(key))
    journal_dir = tmp_path / "journal"
    journal_dir.mkdir()
    monkeypatch.setenv("DELETION_JOURNAL_DIR", str(journal_dir))

    async def scenario():
        async with client("127.0.0.31") as user_client, client("127.0.0.32") as admin_client:
            user, csrf = await register_and_auth(user_client, "delete-me@example.invalid")
            uid = user["id"]
            admin_user, admin_csrf = await register_and_auth(admin_client, "sole-admin@example.invalid")
            account_db.execute("UPDATE users SET role='ADMIN' WHERE id=%s", (admin_user["id"],))

            # Last admin cannot delete themselves
            r_last_admin = await admin_client.request(
                "DELETE",
                "/account",
                json={"current_password": PASSWORD},
                headers={"X-CSRF-Token": admin_csrf},
            )
            assert r_last_admin.status_code == 409
            assert r_last_admin.json()["code"] == "LAST_ADMIN_PROTECTED"

            # Seed tasks (one PROCESSING initially), attempts, results, media_assets, audit_events, journal
            tid = account_db.execute(
                "INSERT INTO tasks(user_id, input_kind, status) VALUES (%s, 'LOCAL', 'PROCESSING') RETURNING id",
                (uid,),
            ).fetchone()[0]
            aid = account_db.execute(
                "INSERT INTO task_attempts(task_id, user_id, attempt_number, lease_generation, status) "
                "VALUES (%s, %s, 1, 1, 'PROCESSING') RETURNING id",
                (tid, uid),
            ).fetchone()[0]
            account_db.execute(
                "INSERT INTO model_calls(task_id, attempt_id, user_id, lease_generation, model_version, adapter_version, prompt_version, policy_version, status) "
                "VALUES (%s, %s, %s, 1, 'qwen', 'v1', 'v1', 'v1', 'RUNNING')",
                (tid, aid, uid),
            )
            account_db.execute(
                "INSERT INTO quota_events(user_id, task_id, event_key, event_type, delta) VALUES (%s, %s, %s, 'SPEND', -1)",
                (uid, tid, str(uuid4())),
            )
            account_db.execute(
                "INSERT INTO task_results(task_id, user_id, language, lease_generation, export_document, presentation) "
                "VALUES (%s, %s, 'zh', 1, '{}', '{}')",
                (tid, uid),
            )
            account_db.execute(
                "INSERT INTO media_assets(task_id, user_id, asset_kind, storage_key, storage_backend) "
                "VALUES (%s, %s, 'ORIGINAL_VIDEO', 's3/key/video.mp4', 'S3')",
                (tid, uid),
            )
            account_db.execute(
                "INSERT INTO audit_events(actor_user_id, target_user_id, task_id, event_type, result, retention_class) "
                "VALUES (%s, %s, %s, 'DELETE', 'RECORDED', 'DELETION_90D')",
                (uid, uid, tid),
            )
            journal_file = journal_dir / f"{tid}.json"
            journal_file.write_text(json.dumps({"task_id": str(tid), "user_id": str(uid), "requested_at": "2026-01-01T00:00:00+00:00"}))

            # Active PROCESSING task blocks account deletion
            r_active = await user_client.request(
                "DELETE",
                "/account",
                json={"current_password": PASSWORD},
                headers={"X-CSRF-Token": csrf},
            )
            assert r_active.status_code == 409
            assert r_active.json()["code"] == "ACTIVE_TASKS_EXIST"

            # Mark task terminal; wrong password fails
            account_db.execute("UPDATE tasks SET status='SUCCEEDED' WHERE id=%s", (tid,))
            r_bad_pw = await user_client.request(
                "DELETE",
                "/account",
                json={"current_password": "wrong-password"},
                headers={"X-CSRF-Token": csrf},
            )
            assert r_bad_pw.status_code == 401

            # Successful hard delete removes all DB rows, S3 keys, journal file, and clears cookie
            r_ok = await user_client.request(
                "DELETE",
                "/account",
                json={"current_password": PASSWORD},
                headers={"X-CSRF-Token": csrf},
            )
            assert r_ok.status_code == 204
            assert deleted_s3_keys == ["s3/key/video.mp4"]
            assert not journal_file.exists()
            assert (await user_client.get("/auth/me")).status_code == 401

            for table, col in (
                ("users", "id"),
                ("sessions", "user_id"),
                ("tasks", "user_id"),
                ("task_attempts", "user_id"),
                ("model_calls", "user_id"),
                ("quota_events", "user_id"),
                ("task_results", "user_id"),
                ("media_assets", "user_id"),
                ("audit_events", "target_user_id"),
            ):
                count = account_db.execute(f"SELECT count(*) FROM {table} WHERE {col}=%s", (uid,)).fetchone()[0]
                assert count == 0, f"Residual rows in {table}"
    asyncio.run(scenario())


def test_multi_account_switch_limit_and_logout(account_db):
    async def scenario():
        async with client("127.0.0.41") as c, client("127.0.0.42") as c4:
            # 1. Register 3 distinct accounts with add_account=True in the same browser client
            users = []
            for idx in range(1, 4):
                r = await c.post(
                    "/auth/register",
                    json={"email": f"multi{idx}@example.invalid", "password": PASSWORD, "username": f"User{idx}", "add_account": True},
                )
                assert r.status_code == 201, r.text
                users.append(r.json()["user"])

            acc_resp = await c.get("/auth/accounts")
            assert acc_resp.status_code == 200
            acc_data = acc_resp.json()
            assert [a["email"] for a in acc_data["accounts"]] == [
                "multi3@example.invalid",
                "multi2@example.invalid",
                "multi1@example.invalid",
            ]
            assert acc_data["accounts"][0]["active"] is True
            assert all(not a["active"] for a in acc_data["accounts"][1:])
            acc_csrf = acc_data["accounts_csrf_token"]

            # 2. 4th account register with add_account=True is blocked with 409 and creates no user
            r4_reg = await c.post(
                "/auth/register",
                json={"email": "multi4@example.invalid", "password": PASSWORD, "add_account": True},
            )
            assert r4_reg.status_code == 409
            assert r4_reg.json()["code"] == "MAX_ACCOUNTS_REACHED"
            assert account_db.execute("SELECT count(*) FROM users WHERE email_normalized='multi4@example.invalid'").fetchone()[0] == 0

            # 4th account login with add_account=True is also blocked with 409
            r4_ext = await c4.post("/auth/register", json={"email": "multi4@example.invalid", "password": PASSWORD})
            assert r4_ext.status_code == 201
            r4_login = await c.post(
                "/auth/login",
                json={"email": "multi4@example.invalid", "password": PASSWORD, "add_account": True},
            )
            assert r4_login.status_code == 409
            assert r4_login.json()["code"] == "MAX_ACCOUNTS_REACHED"

            # Re-logging into an already-signed-in account (multi1) succeeds without exceeding limit
            r1_relogin = await c.post(
                "/auth/login",
                json={"email": "multi1@example.invalid", "password": PASSWORD, "add_account": True},
            )
            assert r1_relogin.status_code == 200
            assert len((await c.get("/auth/accounts")).json()["accounts"]) == 3

            # 3. Switch to multi2 without password (requires valid CSRF) and preserve language_preference
            assert (await c.post("/auth/switch", json={"user_id": users[1]["id"]})).status_code == 403
            acc_csrf = (await c.get("/auth/accounts")).json()["accounts_csrf_token"]
            sw = await c.post(
                "/auth/switch",
                json={"user_id": users[1]["id"]},
                headers={"X-CSRF-Token": acc_csrf},
            )
            assert sw.status_code == 200, sw.text
            assert sw.json()["user"]["email"] == "multi2@example.invalid"
            assert sw.json()["user"]["language_preference"] == "zh"
            csrf2 = sw.json()["csrf_token"]
            assert (await c.patch("/account/preferences", json={"language_preference": "en"}, headers={"X-CSRF-Token": csrf2})).status_code == 200
            assert (await c.get("/auth/me")).json()["user"]["language_preference"] == "en"
            assert any(a["email"] == "multi2@example.invalid" and a["language_preference"] == "en" for a in (await c.get("/auth/accounts")).json()["accounts"])
            assert (await c.get("/auth/me")).json()["user"]["email"] == "multi2@example.invalid"

            # 4. Log out multi3 specifically; multi2 remains active and count drops to 2
            lo3 = await c.post(
                "/auth/logout",
                json={"user_id": users[2]["id"]},
                headers={"X-CSRF-Token": acc_csrf},
            )
            assert lo3.status_code == 204
            assert (await c.get("/auth/me")).json()["user"]["email"] == "multi2@example.invalid"
            remaining_emails = {a["email"] for a in (await c.get("/auth/accounts")).json()["accounts"]}
            assert remaining_emails == {"multi1@example.invalid", "multi2@example.invalid"}

            # Now multi4 can be added
            r4_ok = await c.post(
                "/auth/login",
                json={"email": "multi4@example.invalid", "password": PASSWORD, "add_account": True},
            )
            assert r4_ok.status_code == 200
            assert len((await c.get("/auth/accounts")).json()["accounts"]) == 3

            # 5. Log out current account (multi4) -> guest state (/auth/me -> 401), remaining 2 stay signed in
            csrf4 = r4_ok.json()["csrf_token"]
            assert (await c.post("/auth/logout", headers={"X-CSRF-Token": csrf4})).status_code == 204
            assert (await c.get("/auth/me")).status_code == 401
            guest_acc = (await c.get("/auth/accounts")).json()
            assert {a["email"] for a in guest_acc["accounts"]} == {"multi1@example.invalid", "multi2@example.invalid"}
            assert all(not a["active"] for a in guest_acc["accounts"])

            # 6. Switch from guest state into multi1 without password, then delete multi1 -> multi2 stays signed in
            sw1 = await c.post(
                "/auth/switch",
                json={"user_id": users[0]["id"]},
                headers={"X-CSRF-Token": guest_acc["accounts_csrf_token"]},
            )
            assert sw1.status_code == 200
            csrf1 = sw1.json()["csrf_token"]
            del1 = await c.request("DELETE", "/account", json={"current_password": PASSWORD}, headers={"X-CSRF-Token": csrf1})
            assert del1.status_code == 204
            assert (await c.get("/auth/me")).status_code == 401
            after_del = (await c.get("/auth/accounts")).json()["accounts"]
            assert [a["email"] for a in after_del] == ["multi2@example.invalid"]
    asyncio.run(scenario())
