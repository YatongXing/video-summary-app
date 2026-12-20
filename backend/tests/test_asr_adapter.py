"""Unit tests for modular ASR adapter, transport, registry, and declarative model routing."""
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app import asr_adapter, http_transport, model_selection
from app.dashscope_transport import DASHSCOPE_HOST
from app.media import InputError
from app.model_adapter import AdapterError, ModelRequest, TranscriptSegment, VisualEvidence
from app.openai_compat_adapter import OpenAICompatibleModelAdapter

KEY = 'sk-test-1234567890'
JOB = 'synthetic-asr-task'
RESULT_HOST = 'dashscope-result-bj.oss-cn-beijing.aliyuncs.com'
RESULT_PATH = '/pre/filetrans-16k/fixture.json?Signature=synthetic'
UPLOAD_HOST = 'dashscope-file-fixture.oss-cn-beijing.aliyuncs.com'
UPLOAD_DIR = 'dashscope-instant/fixture/2026-11-12/probe'
AUDIO_URL = f'oss://{UPLOAD_DIR}/fixture.m4a'
AUDIO_BYTES = b'\x00\x00\x00\x1cftypM4A ' + b'synthetic' * 10000


def upload_policy(limit=1024**2, *, expires_in=300, host=UPLOAD_HOST):
    expiration = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
    signed = {'expiration': expiration.isoformat(), 'conditions': [['content-length-range', 0, limit]]}
    return {'data': {'upload_host': 'https://' + host, 'upload_dir': UPLOAD_DIR,
                     'policy': b64encode(json.dumps(signed).encode()).decode(),
                     'signature': 'synthetic-signature', 'oss_access_key_id': 'synthetic-upload-id',
                     'x_oss_object_acl': 'private', 'x_oss_forbid_overwrite': 'true',
                     'expire_in_seconds': 300, 'max_file_size_mb': 1}}


class Reply(io.BytesIO):
    def __init__(self, payload, status=200):
        super().__init__(json.dumps(payload).encode())
        self.status = status


class MockAsrTransport:
    submissions = 0
    uploaded = None

    def __init__(self, host, timeout):
        assert host in (DASHSCOPE_HOST, RESULT_HOST, UPLOAD_HOST) and timeout <= 8
        self.host = host
        self.sock = Mock()

    def request(self, method, path, body, headers):
        if self.host == UPLOAD_HOST:
            assert method == 'POST' and path == '/' and set(headers) == {'Content-Type', 'Content-Length'}
            chunks = list(body)
            assert len(chunks) > 2 and all(len(chunk) <= 65536 for chunk in chunks)
            contents = b''.join(chunks)
            assert int(headers['Content-Length']) == len(contents)
            message = BytesParser(policy=policy.default).parsebytes(
                ('Content-Type: ' + headers['Content-Type'] + '\r\n\r\n').encode() + contents)
            parts = list(message.iter_parts())
            fields = {part.get_param('name', header='Content-Disposition'): part.get_payload(decode=True).decode()
                      for part in parts[:-1]}
            assert fields['OSSAccessKeyId'] == 'synthetic-upload-id' and fields['Signature'] == 'synthetic-signature'
            assert fields['x-oss-object-acl'] == 'private' and fields['x-oss-forbid-overwrite'] == 'true'
            assert fields['success_action_status'] == '200'
            assert parts[-1].get_param('name', header='Content-Disposition') == 'file'
            audio = parts[-1].get_payload(decode=True)
            assert parts[-1].get_content_type() == 'audio/mp4' and audio == AUDIO_BYTES
            type(self).uploaded = 'oss://' + fields['key']
            self.reply = Reply({})
            return
        if self.host == RESULT_HOST:
            assert method == 'GET' and path == RESULT_PATH and not headers and body is None
            self.reply = Reply({'transcripts': [{'channel_id': 0, 'sentences': [
                {'begin_time': 100, 'end_time': 500, 'text': 'Synthetic transcript'},
            ]}]})
            return
        assert headers['Authorization'] == 'Bearer ' + KEY
        if method == 'GET' and path.startswith('/api/v1/uploads?'):
            from urllib.parse import parse_qs, urlsplit
            assert parse_qs(urlsplit(path).query) == {'action': ['getPolicy'], 'model': [asr_adapter.DEFAULT_ASR_MODEL]}
            assert body is None and 'X-DashScope-OssResourceResolve' not in headers
            self.reply = Reply(upload_policy())
            return
        if method == 'POST' and path == asr_adapter.ASR_PATH:
            data = json.loads(body)
            assert headers['X-DashScope-Async'] == 'enable'
            assert headers['X-DashScope-OssResourceResolve'] == 'enable'
            assert data['model'] == asr_adapter.DEFAULT_ASR_MODEL and data['parameters'] == {'channel_id': [0]}
            url, = data['input']['file_urls']
            assert url == type(self).uploaded and url.startswith(f'oss://{UPLOAD_DIR}/') and url.endswith('.m4a')
            type(self).submissions += 1
            self.reply = Reply({'output': {'task_id': JOB, 'task_status': 'PENDING'}})
        elif method == 'GET' and path == '/api/v1/tasks/' + JOB:
            self.reply = Reply({'output': {'task_id': JOB, 'task_status': 'SUCCEEDED', 'results': [
                {'subtask_status': 'SUCCEEDED', 'transcription_url': 'https://' + RESULT_HOST + RESULT_PATH},
            ]}})
        elif method == 'POST' and path == '/api/v1/tasks/' + JOB + '/cancel':
            self.reply = Reply({'output': {'task_id': JOB, 'task_status': 'CANCELED'}})
        else:
            raise AssertionError(f'Unexpected request: {method} {path}')

    def getresponse(self):
        return self.reply

    def close(self):
        pass


class AsrAdapterAndModelRegistryTests(unittest.TestCase):
    def setUp(self):
        self.asr = asr_adapter.DashScopeFileTransAsrAdapter(KEY)
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.path = Path(workspace.name) / 'local-file.m4a'
        self.path.write_bytes(AUDIO_BYTES)
        self.audio = SimpleNamespace(start_seconds=1.25, end_seconds=3)
        self.phase = Mock()
        MockAsrTransport.submissions = 0
        MockAsrTransport.uploaded = None

    def test_upload_and_transcribe_pts(self):
        with patch.object(http_transport.http.client, 'HTTPSConnection', MockAsrTransport):
            url = self.asr.upload_audio(self.path, lambda: True)
            segments = self.asr.transcribe(url, self.audio, 3, lambda: True, self.phase)
        self.assertEqual(url, MockAsrTransport.uploaded)
        self.assertEqual(segments, (TranscriptSegment(1.35, 1.75, 'Synthetic transcript'),))
        self.assertEqual([entry.args for entry in self.phase.call_args_list], [
            ('ASR_SUBMITTING',), ('ASR_WAITING', JOB), ('ASR_COMPLETE',),
        ])

    def test_upload_limit_and_untrusted_destination_are_rejected_before_post(self):
        for document, kind in ((upload_policy(len(AUDIO_BYTES) + 5), 'evidence_budget'),
                               (upload_policy(host='example.invalid'), 'invalid_response')):
            with self.subTest(kind=kind), patch.object(http_transport, 'json_request', return_value=document), \
                    patch.object(http_transport.http.client, 'HTTPSConnection') as connection:
                with self.assertRaises(AdapterError) as raised:
                    self.asr.upload_audio(self.path, lambda: True)
                self.assertEqual(raised.exception.kind, kind)
                connection.assert_not_called()

    def test_upload_refreshes_explicit_expiry_only_once(self):
        class Expired(io.BytesIO):
            status = 403

        class ExpiringTransport(MockAsrTransport):
            posts = 0

            def request(self, method, path, body, headers):
                super().request(method, path, body, headers)
                if self.host == UPLOAD_HOST:
                    type(self).posts += 1
                    if type(self).posts == 1:
                        self.reply = Expired(b'<Error><Message>Invalid according to Policy: Policy expired.</Message></Error>')

        with patch.object(http_transport.http.client, 'HTTPSConnection', ExpiringTransport):
            url = self.asr.upload_audio(self.path, lambda: True)
        self.assertEqual(url, ExpiringTransport.uploaded)
        self.assertEqual(ExpiringTransport.posts, 2)

    def test_upload_lost_response_is_never_replayed(self):
        class LostResponse(MockAsrTransport):
            posts = 0

            def getresponse(self):
                if self.host == UPLOAD_HOST:
                    type(self).posts += 1
                    raise TimeoutError
                return super().getresponse()

        with patch.object(http_transport.http.client, 'HTTPSConnection', LostResponse):
            with self.assertLogs('app.qianwen_temp_upload', 'WARNING'), self.assertRaises(AdapterError) as raised:
                self.asr.upload_audio(self.path, lambda: True)
        self.assertEqual(raised.exception.kind, 'timeout')
        self.assertEqual(LostResponse.posts, 1)

    def test_transcript_bounds_and_successful_silence(self):
        self.assertEqual(asr_adapter._transcript({'transcripts': [{'channel_id': 0, 'sentences': []}]}, self.audio, 3), ())
        for start, end in ((-1, 100), (200, 100), (100, 3000), (True, 200)):
            with self.subTest(start=start, end=end), self.assertRaises(AdapterError):
                asr_adapter._transcript({'transcripts': [{'channel_id': 0, 'sentences': [
                    {'begin_time': start, 'end_time': end, 'text': 'invalid'},
                ]}]}, self.audio, 3)

    def test_live_asr_result_path_is_accepted_and_untrusted_rejected(self):
        path = '/prod/qwen-audio-3.1-asr-flash-filetrans/20261113/15%3A11/example-task-1.json'
        query = '?Expires=0&OSSAccessKeyId=fixture&Signature=synthetic'
        self.assertEqual(asr_adapter.result_location('https://' + RESULT_HOST + path + query),
                         (RESULT_HOST, path + query))
        for url in ('http://'+RESULT_HOST+RESULT_PATH, 'https://127.0.0.1/file',
                    'https://'+RESULT_HOST+'@example.invalid'+RESULT_PATH,
                    'https://'+RESULT_HOST+'/unrelated?Signature=synthetic',
                    'https://'+RESULT_HOST+'/prod/unrelated/20261113/15%3A11/file.json?Signature=synthetic',
                    'https://'+RESULT_HOST+'/prod/'+asr_adapter.DEFAULT_ASR_MODEL+'/20261113/15%3A11/file.json'):
            with self.subTest(url=url), self.assertRaises(AdapterError):
                asr_adapter.result_location(url)

    def test_unknown_submission_keeps_phase_and_never_retries(self):
        with patch.object(http_transport, 'json_request', side_effect=AdapterError('timeout')) as transport:
            with self.assertRaises(AdapterError):
                self.asr.transcribe(AUDIO_URL, self.audio, 3, lambda: True, self.phase)
        transport.assert_called_once()
        self.phase.assert_called_once_with('ASR_SUBMITTING')

    def test_asr_empty_result_is_distinct_from_service_failure(self):
        ack = {'output': {'task_id': JOB, 'task_status': 'PENDING'}}
        for fields, no_words in (
                ({'code': 'ASR_RESPONSE_HAVE_NO_WORDS'}, True),
                ({'results': [{'subtask_status': 'FAILED', 'code': 'ASR_RESPONSE_HAVE_NO_WORDS'}]}, True),
                ({'code': 'ASR_RESPONSE_HAVE_NO_WORDS',
                  'results': [{'subtask_status': 'FAILED', 'code': 'FILE_DOWNLOAD_FAILED'}]}, False),
                ({'code': 'ASR_RESPONSE_HAVE_NO_WORDS',
                  'results': [{'subtask_status': 'FAILED'}, {'subtask_status': 'FAILED'}]}, True),
                ({'code': 'InternalError'}, False)):
            with self.subTest(fields=fields):
                self.phase.reset_mock()
                done = {'output': {'task_id': JOB, 'task_status': 'FAILED', **fields}}
                with patch.object(http_transport, 'json_request', side_effect=[ack, done]) as http:
                    if no_words:
                        self.assertEqual(self.asr.transcribe(AUDIO_URL, self.audio, 3, lambda: None, self.phase), ())
                    else:
                        with self.assertRaises(AdapterError) as failure:
                            self.asr.transcribe(AUDIO_URL, self.audio, 3, lambda: None, self.phase)
                        self.assertEqual(failure.exception.kind, 'unavailable')
                self.assertEqual(http.call_count, 2)
                self.assertEqual(self.phase.call_args_list[-1].args, ('ASR_COMPLETE' if no_words else 'FINISHED',))

    def test_asr_poll_retries_transient_disconnect_and_5xx_without_retrying_definitive_errors(self):
        from app.preprocess import PreparedAudio
        audio = PreparedAudio(Path('audio.m4a'), 0.0, 2.0)

        def poll_case(outcomes, expected_calls):
            calls = []

            def fake_api(method, path, checkpoint, body=None, *, temporary_audio=False):
                calls.append((method, path))
                if method == 'POST' and path == asr_adapter.ASR_PATH:
                    return {'output': {'task_id': JOB, 'task_status': 'PENDING'}}
                if method == 'POST' and path.endswith('/cancel'):
                    return {}
                outcome = outcomes.pop(0)
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome

            with patch.object(self.asr, '_api', side_effect=fake_api), \
                 patch.object(http_transport, 'json_request', return_value={
                     'transcripts': [{'channel_id': 0, 'sentences': [{'begin_time': 0, 'end_time': 1000, 'text': 'Recovered'}]}]
                 }), \
                 patch.object(asr_adapter.time, 'sleep'):
                result = self.asr.transcribe(AUDIO_URL, audio, 2.0, lambda: True, self.phase)
            self.assertEqual([s.text for s in result], ['Recovered'])
            self.assertEqual(calls, expected_calls)

        poll_case(
            [
                AdapterError('unavailable'),
                http_transport.ProviderStatus(503),
                {'output': {'task_id': JOB, 'task_status': 'SUCCEEDED',
                            'results': [{'subtask_status': 'SUCCEEDED',
                                         'transcription_url': f'https://{RESULT_HOST}{RESULT_PATH}'}]}},
            ],
            [('POST', asr_adapter.ASR_PATH), ('GET', f'/api/v1/tasks/{JOB}'),
             ('GET', f'/api/v1/tasks/{JOB}'), ('GET', f'/api/v1/tasks/{JOB}')],
        )

        for terminal_err, expected_kind in (
            ([AdapterError('unavailable'), http_transport.ProviderStatus(503), AdapterError('unavailable')], 'unavailable'),
            ([http_transport.ProviderStatus(400)], 'invalid_response'),
            ([http_transport.ProviderStatus(401)], 'auth'),
        ):
            calls = []

            def failing_api(method, path, checkpoint, body=None, *, temporary_audio=False):
                calls.append((method, path))
                if method == 'POST' and path == asr_adapter.ASR_PATH:
                    return {'output': {'task_id': JOB, 'task_status': 'PENDING'}}
                if method == 'POST' and path.endswith('/cancel'):
                    return {}
                raise terminal_err.pop(0)

            with patch.object(self.asr, '_api', side_effect=failing_api), \
                 patch.object(asr_adapter.time, 'sleep'), \
                 self.assertRaises(AdapterError) as raised:
                self.asr.transcribe(AUDIO_URL, audio, 2.0, lambda: True, self.phase)
            self.assertEqual(raised.exception.kind, expected_kind)
            self.assertEqual(calls.count(('POST', asr_adapter.ASR_PATH)), 1)

    def test_predefined_asr_models_and_env_overrides(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(asr_adapter.default_asr_model_id(), 'qwen-audio-3.1-asr-flash-filetrans')
            self.assertEqual(
                asr_adapter.available_asr_models(),
                [
                    'qwen-audio-3.1-asr-flash-filetrans',
                    'qwen-audio-3.0-asr-flash-filetrans',
                    'fun-asr',
                    'fun-asr-flash-2026-06-15',
                ],
            )
            self.assertEqual(asr_adapter.validate_asr_choice(None), 'qwen-audio-3.1-asr-flash-filetrans')
            self.assertEqual(asr_adapter.validate_asr_choice('fun-asr'), 'fun-asr')
            with self.assertRaises(InputError) as raised:
                asr_adapter.validate_asr_choice('unknown-asr-model')
            self.assertEqual(raised.exception.code, 'INVALID_ASR_MODEL')

        with patch.dict(
            os.environ,
            {
                'ASR_MODEL': 'fun-asr-flash-2026-06-15',
                'AVAILABLE_ASR_MODELS': 'fun-asr, fun-asr-flash-2026-06-15',
            },
            clear=True,
        ):
            self.assertEqual(asr_adapter.default_asr_model_id(), 'fun-asr-flash-2026-06-15')
            self.assertEqual(
                asr_adapter.available_asr_models(),
                ['fun-asr-flash-2026-06-15', 'fun-asr'],
            )
            self.assertEqual(asr_adapter.validate_asr_choice(''), 'fun-asr-flash-2026-06-15')

    def test_register_custom_asr_model(self):
        custom_id = 'whisper-local-v3'
        spec = asr_adapter.AsrModelSpec(
            id=custom_id,
            display_name='Whisper Local v3',
            enabled=lambda: True,
            adapter_factory=lambda api_key: ('custom-asr', custom_id, api_key),
        )
        try:
            asr_adapter.register_asr_model(spec)
            with patch.dict(os.environ, {}, clear=True):
                self.assertIn(custom_id, asr_adapter.available_asr_models())
                self.assertEqual(asr_adapter.build_asr_adapter(custom_id, 'ignored'), ('custom-asr', custom_id, 'ignored'))
        finally:
            asr_adapter.ASR_REGISTRY.pop(custom_id, None)

    def test_result_location_accepts_all_predefined_asr_models_and_rejects_untrusted_host(self):
        for model_id in (
            'qwen-audio-3.1-asr-flash-filetrans',
            'qwen-audio-3.0-asr-flash-filetrans',
            'fun-asr',
            'fun-asr-flash-2026-06-15',
        ):
            with self.subTest(model_id=model_id):
                url = f'https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/prod/{model_id}/20261219/03%3A15/job-1.json?Signature=abc'
                host, path = asr_adapter.result_location(url, asr_model=model_id)
                self.assertEqual(host, 'dashscope-result-bj.oss-cn-beijing.aliyuncs.com')
                self.assertIn(f'/prod/{model_id}/', path)

        with self.assertRaises(AdapterError) as raised:
            asr_adapter.result_location(
                'https://evil.example.com/prod/fun-asr/20261219/03%3A15/job-1.json?Signature=abc',
                asr_model='fun-asr',
            )
        self.assertEqual(raised.exception.kind, 'invalid_response')

    def test_unified_adapters_and_alias_routing(self):
        req = ModelRequest(60.0, (VisualEvidence(0.0, b'JPEG'),))
        with patch.dict(
            os.environ,
            {
                'DASHSCOPE_API_KEY': KEY,
                'DEEPSEEK_ENABLED': 'auto',
                'QWEN_FLASH_ENABLED': 'auto',
                'DEEPSEEK_MODEL': 'deepseek-v4.1-flash-1017',
            },
            clear=True,
        ):
            self.assertEqual(
                model_selection.available_models(),
                ['qwen3.8-omni-flash', 'qwen3.8-flash', 'deepseek-v4.1-flash-1017'],
            )
            self.assertEqual(model_selection.resolve_model_alias('deepseek-v4.1-flash'), 'deepseek-v4.1-flash-1017')
            self.assertEqual(model_selection.validate_choice('deepseek-v4.1-flash'), 'deepseek-v4.1-flash-1017')

            omni = model_selection.build_adapter('qwen3.8-omni-flash')
            flash = model_selection.build_adapter('qwen3.8-flash')
            ds = model_selection.build_adapter('deepseek-v4.1-flash')
            for a in (omni, flash, ds):
                self.assertIsInstance(a, OpenAICompatibleModelAdapter)

            omni_payload = json.loads(omni.summary_payload(req))
            flash_payload = json.loads(flash.summary_payload(req))
            ds_payload = json.loads(ds.summary_payload(req))
            self.assertEqual(omni.model_version, 'qwen3.8-omni-flash')
            self.assertEqual(flash.model_version, 'qwen3.8-flash')
            self.assertEqual(ds.model_version, 'deepseek-v4.1-flash-1017')

            for name, payload in (('omni', omni_payload), ('flash', flash_payload), ('deepseek', ds_payload)):
                with self.subTest(adapter=name):
                    self.assertNotIn('modalities', payload)
                    self.assertNotIn('vl_high_resolution_images', payload)
                    self.assertNotIn('enable_search', payload)
                    self.assertIs(payload['enable_thinking'], True)
            self.assertEqual(set(omni_payload), set(flash_payload))
            self.assertEqual(set(omni_payload), set(ds_payload))


if __name__ == '__main__':
    unittest.main()
