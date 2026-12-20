"""Unit tests for auto model mode selection and idempotent deployment bootstrap."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from app import deployment, model_selection
from app.openai_compat_adapter import OpenAICompatibleModelAdapter
from app.worker import _configured_processor


KEY = 'sk-test-1234567890'


class AutoModelModeTests(unittest.TestCase):
    def test_model_selection_auto_and_explicit_modes(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(model_selection.has_dashscope_key())
            self.assertFalse(model_selection.model_calls_enabled())
            self.assertFalse(model_selection.deepseek_enabled())

        with patch.dict(
            os.environ,
            {'DASHSCOPE_API_KEY_CONFIGURED': 'true', 'DEEPSEEK_ENABLED': 'auto'},
            clear=True,
        ):
            self.assertTrue(model_selection.has_dashscope_key())
            self.assertTrue(model_selection.deepseek_enabled())

        with patch.dict(
            os.environ,
            {
                'DASHSCOPE_API_KEY': KEY,
                'MODEL_CALLS_ENABLED': 'auto',
                'DEEPSEEK_ENABLED': 'auto',
            },
            clear=True,
        ):
            self.assertTrue(model_selection.model_calls_enabled())
            self.assertTrue(model_selection.deepseek_enabled())

        with patch.dict(
            os.environ,
            {
                'DASHSCOPE_API_KEY': KEY,
                'WORKER_PROCESSOR_MODE': 'offline',
                'MODEL_CALLS_ENABLED': 'false',
                'DEEPSEEK_ENABLED': 'auto',
            },
            clear=True,
        ):
            self.assertFalse(model_selection.model_calls_enabled())
            self.assertFalse(model_selection.deepseek_enabled())

    def test_worker_configured_processor_auto_mode(self):
        # Empty key in auto mode -> offline (None adapter)
        with patch.dict(
            os.environ,
            {
                'WORKER_PROCESSOR_MODE': 'auto',
                'MODEL_CALLS_ENABLED': 'auto',
                'DEEPSEEK_ENABLED': 'auto',
                'DASHSCOPE_API_KEY': '',
            },
            clear=True,
        ):
            with patch('app.pipeline.run_pipeline') as pipeline:
                _configured_processor()(SimpleNamespace(task={'requested_model': 'qwen3.8-omni-flash'}))
                self.assertIsNone(pipeline.call_args.kwargs['adapter'])

        # Key present in auto mode -> Qwen + DeepSeek enabled
        with patch.dict(
            os.environ,
            {
                'WORKER_PROCESSOR_MODE': 'auto',
                'MODEL_CALLS_ENABLED': 'auto',
                'DEEPSEEK_ENABLED': 'auto',
                'DASHSCOPE_API_KEY': KEY,
            },
            clear=True,
        ):
            with patch('app.pipeline.run_pipeline') as pipeline:
                _configured_processor()(SimpleNamespace(task={'requested_model': 'qwen3.8-omni-flash'}))
                self.assertIsInstance(pipeline.call_args.kwargs['adapter'], OpenAICompatibleModelAdapter)
                self.assertEqual(pipeline.call_args.kwargs['adapter'].model_version, 'qwen3.8-omni-flash')
                _configured_processor()(SimpleNamespace(task={'requested_model': 'deepseek-v4.1-flash'}))
                self.assertEqual(pipeline.call_count, 2)

        # Key present but DEEPSEEK_ENABLED=false -> Qwen enabled, DeepSeek rejected
        with patch.dict(
            os.environ,
            {
                'WORKER_PROCESSOR_MODE': 'auto',
                'MODEL_CALLS_ENABLED': 'auto',
                'DEEPSEEK_ENABLED': 'false',
                'DASHSCOPE_API_KEY': KEY,
            },
            clear=True,
        ):
            ctx = SimpleNamespace(task={'requested_model': 'deepseek-v4.1-flash'}, fail=MagicMock())
            _configured_processor()(ctx)
            ctx.fail.assert_called_once_with('EXTERNAL_UNAVAILABLE', 'MODEL_DISABLED')


class BootstrapUnitTests(unittest.TestCase):
    def _env(self, root: Path) -> dict[str, str]:
        return {
            'MAINTENANCE_GATE_REQUIRED': 'true',
            'MODEL_CALLS_ENABLED': 'false',
            'INITIAL_DATABASE_URL': 'postgresql://vsa_init:init-pw@db:5432/video_summary',
            'MAINTENANCE_DATABASE_URL': 'postgresql://vsa_maint:maint-pw@db:5432/video_summary',
            'RUNTIME_DATABASE_URL': 'postgresql://vsa_runtime:runtime-pw@db:5432/video_summary',
            'DELETION_JOURNAL_DIR': str(root),
        }

    def test_bootstrap_rejects_inconsistent_state(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # DB has existing objects, but roles and identity.json do not exist
            conn = MagicMock()
            conn.__enter__ = MagicMock(return_value=conn)
            conn.__exit__ = MagicMock(return_value=False)
            conn.execute.side_effect = [
                MagicMock(fetchone=MagicMock(return_value=(3,))),
                MagicMock(fetchall=MagicMock(return_value=[])),
            ]
            with patch.dict(os.environ, self._env(root), clear=True):
                with patch('app.deployment.psycopg.connect', return_value=conn):
                    with self.assertRaisesRegex(ValueError, '^INCONSISTENT_INSTANCE_STATE$'):
                        deployment.bootstrap()

    def test_bootstrap_fresh_and_idempotent_existing(self):
        import tempfile

        deployment_id = '11111111-1111-4111-8111-111111111111'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = self._env(root)

            def fake_connect(dsn, **_kwargs):
                conn = MagicMock()
                conn.__enter__ = MagicMock(return_value=conn)
                conn.__exit__ = MagicMock(return_value=False)
                if 'vsa_init' in dsn:
                    def exec_init(sql_stmt, *_args):
                        text = str(sql_stmt)
                        res = MagicMock()
                        if 'pg_class' in text:
                            res.fetchone.return_value = (0,) if not (root / 'identity.json').exists() else (5,)
                        elif 'pg_roles' in text:
                            res.fetchall.return_value = [] if not (root / 'identity.json').exists() else [('vsa_maint',), ('vsa_runtime',)]
                        elif 'current_database' in text:
                            res.fetchone.return_value = ('video_summary',)
                        return res
                    conn.execute.side_effect = exec_init
                elif 'vsa_runtime' in dsn:
                    def exec_runtime(sql_stmt, *_args):
                        text = str(sql_stmt)
                        res = MagicMock()
                        if 'SELECT current_user' in text:
                            res.fetchone.return_value = ('vsa_runtime',)
                        else:
                            res.fetchone.return_value = (False,)
                        return res
                    conn.execute.side_effect = exec_runtime
                else:
                    def exec_maint(sql_stmt, *_args):
                        res = MagicMock()
                        res.fetchone.return_value = {'deployment_id': deployment_id}
                        return res
                    conn.execute.side_effect = exec_maint
                return conn

            def fake_journal_init():
                (root / 'identity.json').write_text(json.dumps({'deployment_id': deployment_id}), encoding='utf-8')

            def fake_set_state(state, connection=None):
                runtime_dir = root / 'runtime'
                runtime_dir.mkdir(exist_ok=True)
                data = {'deployment_id': deployment_id, 'state': state}
                (runtime_dir / 'maintenance.json').write_text(json.dumps(data), encoding='utf-8')
                return data

            def fake_read_state(connection=None):
                return json.loads((root / 'runtime' / 'maintenance.json').read_text(encoding='utf-8'))

            with patch.dict(os.environ, env, clear=True):
                with (
                    patch('app.deployment.psycopg.connect', side_effect=fake_connect),
                    patch('app.object_store.ensure_bucket', return_value=True),
                    patch('app.migrate.run_migrations', return_value=['001_initial_schema.sql']),
                    patch('app.deletion_control.initialize', side_effect=fake_journal_init),
                    patch('app.maintenance.set_state', side_effect=fake_set_state),
                    patch('app.maintenance.read_state', side_effect=fake_read_state),
                ):
                    first = deployment.bootstrap()
                    self.assertEqual(first['status'], 'initialized')
                    self.assertEqual(first['maintenance'], 'OPEN')
                    self.assertTrue((root / 'runtime' / 'producer-ready').is_file())

                    # Simulate operator closing maintenance gate before restart
                    fake_set_state('CLOSED')
                    second = deployment.bootstrap()
                    self.assertEqual(second['status'], 'ready')
                    self.assertEqual(second['maintenance'], 'CLOSED')


if __name__ == '__main__':
    unittest.main()
