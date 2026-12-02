"""No-network contract tests for Qwen temp-OSS video upload and inference."""
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
import http.client
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app.model_adapter import AdapterError, ModelRequest
from app.qwen_adapter import HOST, MODEL, PATH, QwenModelAdapter
from app.worker import _configured_processor


KEY = 'sk-ws-synthetic-fixture'
VIDEO_BYTES = b'\x00\x00\x00\x18ftypmp42' + b'synthetic-video' * 5000
UPLOAD_HOST = 'dashscope-file-mgr.oss-cn-beijing.aliyuncs.com'
UPLOAD_DIR = 'dashscope-instant/fixture/2026-11-30/probe'
TEMP_URL = f'oss://{UPLOAD_DIR}/0123456789abcdef0123456789abcdef.mp4'
TASK_ID = '10000000-0000-4000-8000-000000000001'
REQUEST_ID = '20000000-0000-4000-8000-000000000002'


def stream_fixture(summary_extra='', *, finish_reason='stop', chunk_id='chatcmpl-fixture'):
    output = (
        '# 测试视频解析笔记\n\n'
        '## 1. 核心观察\n\n'
        '- **画面与声音**：蓝色画面和合成音。'
        + summary_extra
        + '\n\n## 总结与启示\n\n- 完成核心要点验证。'
    )
    chunks = [
        dict(id=chunk_id, choices=[dict(delta=dict(content=output[:24]))]),
        dict(id=chunk_id, choices=[dict(delta=dict(content=output[24:]), finish_reason=finish_reason)]),
        dict(id=chunk_id, choices=[], usage=dict(prompt_tokens=270, completion_tokens=21)),
    ]
    return b''.join(b'data: ' + json.dumps(chunk, ensure_ascii=False).encode() + b'\n\n' for chunk in chunks) + b'data: [DONE]\n\n'


def upload_policy(limit=1024**3, *, max_mb=1024, expires_in=300, host=UPLOAD_HOST, directory=UPLOAD_DIR):
    expiration = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
    signed = {'expiration': expiration.isoformat(), 'conditions': [['content-length-range', 0, limit]]}
    return {'data': {
        'upload_host': 'https://' + host,
        'upload_dir': directory,
        'policy': b64encode(json.dumps(signed).encode()).decode(),
        'signature': 'synthetic-signature',
        'oss_access_key_id': 'synthetic-upload-id',
        'x_oss_object_acl': 'private',
        'x_oss_forbid_overwrite': 'true',
        'expire_in_seconds': 300,
        'max_file_size_mb': max_mb,
    }}


class Response(io.BytesIO):
    status = 200

    def getheader(self, key, default=''):
        return 'text/event-stream' if key.lower() == 'content-type' else default


class JsonResponse(io.BytesIO):
    def __init__(self, payload, status=200):
        super().__init__(json.dumps(payload).encode())
        self.status = status

    def read1(self, size=-1):
        return self.read(size)


class MockTransport:
    """Use only in tests. Any second inference request on this transport fails."""
    def __init__(self, host, timeout):
        assert host == HOST and timeout > 0
        self.requests = 0

    def request(self, method, path, body, headers):
        self.requests += 1
        assert self.requests == 1 and method == 'POST' and path == PATH
        assert headers['Authorization'] == 'Bearer ' + KEY
        assert headers.get('X-DashScope-OssResourceResolve') == 'enable'
        assert TASK_ID.encode() not in body
        payload = json.loads(body)
        assert payload['messages'][0]['content'][0]['video_url']['url'] == TEMP_URL
        assert payload['model'] == MODEL
        assert payload['reasoning_effort'] == 'none' and payload['enable_search'] is False
        assert 'response_format' not in payload
        assert payload['stream'] and payload['stream_options']['include_usage']

    def getresponse(self):
        return Response(stream_fixture())

    def close(self):
        pass


class MockUploadTransport:
    uploaded = None
    last_part_filename = None
    last_part_content_type = None
    posts = 0

    def __init__(self, host, timeout):
        assert host in (HOST, UPLOAD_HOST) and timeout <= 8
        self.host = host
        self.reply = None

    def request(self, method, path, body=None, headers=None):
        headers = headers or {}
        if self.host == HOST:
            assert method == 'GET'
            assert path == f'/api/v1/uploads?action=getPolicy&model={MODEL}'
            assert headers['Authorization'] == 'Bearer ' + KEY
            self.reply = JsonResponse(upload_policy())
            return
        type(self).posts += 1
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
        assert fields['OSSAccessKeyId'] == 'synthetic-upload-id'
        assert fields['Signature'] == 'synthetic-signature'
        assert fields['x-oss-object-acl'] == 'private'
        assert fields['x-oss-forbid-overwrite'] == 'true'
        assert fields['key'].startswith(UPLOAD_DIR + '/')
        file_part = parts[-1]
        assert file_part.get_payload(decode=True) == VIDEO_BYTES
        type(self).last_part_filename = file_part.get_filename()
        type(self).last_part_content_type = file_part.get_content_type()
        type(self).uploaded = 'oss://' + fields['key']
        self.reply = Response(b'')

    def getresponse(self):
        return self.reply

    def close(self):
        pass


class QwenTests(unittest.TestCase):
    def setUp(self):
        self.adapter = QwenModelAdapter(KEY)
        self.request = ModelRequest(3, (), video_url=TEMP_URL, task_id=TASK_ID)
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.video_path = Path(temp_dir.name) / 'sample.mp4'
        self.video_path.write_bytes(VIDEO_BYTES)
        MockUploadTransport.uploaded = None
        MockUploadTransport.last_part_filename = None
        MockUploadTransport.last_part_content_type = None
        MockUploadTransport.posts = 0

    def test_single_language_markdown_video_and_usage(self):
        with patch('app.qwen_adapter.http.client.HTTPSConnection', MockTransport):
            result = self.adapter.analyze(self.request, lambda: True)
        self.assertEqual(set(result.localized_candidates), {'zh'})
        self.assertEqual(result.candidate['note_style'], 'detailed')
        self.assertIn('# 测试视频解析笔记', result.candidate['markdown'])
        self.assertEqual(result.request_id, 'chatcmpl-fixture')
        self.assertEqual(result.usage.input_tokens, 270)
        self.assertEqual(result.usage.output_tokens, 21)

    def test_finish_length_is_classified_as_output_truncated(self):
        class LengthTruncated(MockTransport):
            def getresponse(self):
                return Response(stream_fixture(finish_reason='length', chunk_id=REQUEST_ID))

        with patch('app.qwen_adapter.http.client.HTTPSConnection', LengthTruncated):
            with self.assertLogs('app.qwen_adapter', level='WARNING'), self.assertRaises(AdapterError) as raised:
                self.adapter.analyze(self.request)
        self.assertEqual(raised.exception.kind, 'output_truncated')
        self.assertEqual(raised.exception.request_id, REQUEST_ID)
        self.assertEqual(raised.exception.usage.output_tokens, 21)

    def test_upload_video_mp4_and_mov_temp_oss(self):
        for filename, expected_name, expected_mime, expected_ext in (
            ('clip.mp4', 'video.mp4', 'video/mp4', '.mp4'),
            ('clip.MOV', 'video.mov', 'video/quicktime', '.mov'),
        ):
            with self.subTest(filename=filename), patch('http.client.HTTPSConnection', MockUploadTransport):
                uri = self.adapter.upload_video(self.video_path, filename, lambda: True)
            self.assertEqual(uri, MockUploadTransport.uploaded)
            self.assertTrue(uri.endswith(expected_ext))
            self.assertEqual(MockUploadTransport.last_part_filename, expected_name)
            self.assertEqual(MockUploadTransport.last_part_content_type, expected_mime)

    def test_upload_video_rejects_oversize_untrusted_and_cancelled(self):
        for policy_doc, kind in (
            (upload_policy(len(VIDEO_BYTES) - 1, max_mb=1), 'temp_upload_too_large'),
            (upload_policy(host='example.invalid'), 'invalid_response'),
            (upload_policy(directory='other-prefix/fixture'), 'invalid_response'),
        ):
            with self.subTest(kind=kind), \
                    patch('app.qianwen_temp_upload.fetch_policy', return_value=policy_doc), \
                    patch('http.client.HTTPSConnection') as transport:
                with self.assertRaises(AdapterError) as raised:
                    self.adapter.upload_video(self.video_path, 'video.mp4', lambda: True)
                self.assertEqual(raised.exception.kind, kind)
                transport.assert_not_called()

        with patch('http.client.HTTPSConnection') as transport:
            with self.assertRaises(AdapterError) as cancelled:
                self.adapter.upload_video(self.video_path, 'video.mp4', lambda: False)
            self.assertEqual(cancelled.exception.kind, 'cancelled')
            transport.assert_not_called()

    def test_upload_video_refreshes_expired_policy_once(self):
        class Expired(io.BytesIO):
            status = 403

        class ExpiringUploadTransport(MockUploadTransport):
            def request(self, method, path, body=None, headers=None):
                super().request(method, path, body, headers)
                if self.host == UPLOAD_HOST and type(self).posts == 1:
                    self.reply = Expired(b'<Error><Message>Invalid according to Policy: Policy expired.</Message></Error>')

        with patch('http.client.HTTPSConnection', ExpiringUploadTransport):
            uri = self.adapter.upload_video(self.video_path, 'video.mp4', lambda: True)
        self.assertEqual(uri, ExpiringUploadTransport.uploaded)
        self.assertEqual(ExpiringUploadTransport.posts, 2)

    def test_upload_video_lost_response_is_never_replayed(self):
        class LostResponse(MockUploadTransport):
            def getresponse(self):
                if self.host == UPLOAD_HOST:
                    raise TimeoutError
                return super().getresponse()

        with patch('http.client.HTTPSConnection', LostResponse):
            with self.assertLogs('app.qianwen_temp_upload', 'WARNING'), self.assertRaises(AdapterError) as raised:
                self.adapter.upload_video(self.video_path, 'video.mp4', lambda: True)
        self.assertEqual(raised.exception.kind, 'timeout')
        self.assertEqual(LostResponse.posts, 1)

    def test_rejects_inline_open_video_and_untrusted_video_url(self):
        invalid_requests = (
            ModelRequest(3, (), open_video=lambda: io.BytesIO(VIDEO_BYTES), task_id=TASK_ID),
            ModelRequest(3, (), video_url='https://example.invalid/vsa-qwen/video.mp4', task_id=TASK_ID),
            ModelRequest(3, (), video_url='oss://other-bucket/video.mp4', task_id=TASK_ID),
        )
        with patch('app.qwen_adapter.http.client.HTTPSConnection') as transport:
            for req in invalid_requests:
                with self.subTest(req=req), self.assertRaises(AdapterError) as raised:
                    self.adapter.analyze(req, lambda: True)
                self.assertEqual(raised.exception.kind, 'input')
            with self.assertRaises(AdapterError) as cancelled:
                self.adapter.analyze(self.request, lambda: False)
            self.assertEqual(cancelled.exception.kind, 'cancelled')
            transport.assert_not_called()

    def test_rejects_leaked_temp_oss_path_in_output(self):
        class Leaked(MockTransport):
            def getresponse(self):
                return Response(stream_fixture(' oss://dashscope-instant/fixture/leak.mp4'))

        with patch('app.qwen_adapter.http.client.HTTPSConnection', Leaked):
            with self.assertRaises(AdapterError) as raised:
                self.adapter.analyze(self.request)
        self.assertEqual(raised.exception.kind, 'invalid_response')

    def test_truncated_response_preserves_usage(self):
        class Truncated(MockTransport):
            def getresponse(self):
                return Response(stream_fixture().replace(b'data: [DONE]\n\n', b''))
        with patch('app.qwen_adapter.http.client.HTTPSConnection', Truncated):
            with self.assertRaises(AdapterError) as raised:
                self.adapter.analyze(self.request)
        self.assertEqual(raised.exception.kind, 'invalid_response')
        self.assertEqual(raised.exception.usage.input_tokens, 270)

    def test_provider_statuses_do_not_retry(self):
        for status, kind in ((401, 'auth'), (429, 'rate_limit'), (413, 'input'), (503, 'unavailable')):
            with self.subTest(status=status):
                class ErrorTransport(MockTransport):
                    def getresponse(self):
                        response = Response()
                        response.status = status
                        return response
                with patch('app.qwen_adapter.http.client.HTTPSConnection', side_effect=ErrorTransport) as transport:
                    with self.assertRaises(AdapterError) as raised:
                        self.adapter.analyze(self.request)
                    self.assertEqual(raised.exception.kind, kind)
                    transport.assert_called_once()

    def failure_log(self, transport, request=None):
        with patch('app.qwen_adapter.http.client.HTTPSConnection', side_effect=transport) as connection:
            with self.assertLogs('app.qwen_adapter', level='WARNING') as logs:
                with self.assertRaises(AdapterError) as raised:
                    self.adapter.analyze(request or self.request)
            connection.assert_called_once()
        self.assertEqual(len(logs.output), 1)
        self.assertNotIn(KEY, logs.output[0])
        self.assertNotIn(TEMP_URL, logs.output[0])
        self.assertNotIn('private fixture content', logs.output[0])
        return raised.exception, json.loads(logs.output[0].split('QWEN_CALL_FAILED ', 1)[1])

    def test_http_failure_records_status_known_code_and_body_request_id(self):
        class JsonFailureResponse(Response):
            status = 503

            def getheader(self, key, default=''):
                return 'application/json' if key.lower() == 'content-type' else default

        class JsonFailure(MockTransport):
            def getresponse(self):
                return JsonFailureResponse(json.dumps({
                    'error': {'code': 'ServiceUnavailable', 'message': f'{KEY} {TEMP_URL} private fixture content'},
                    'request_id': REQUEST_ID,
                }).encode())

        error, entry = self.failure_log(JsonFailure)
        self.assertEqual(error.kind, 'unavailable')
        self.assertEqual(error.request_id, REQUEST_ID)
        self.assertEqual(entry['task_id'], TASK_ID)
        self.assertEqual(entry['http_status'], 503)
        self.assertEqual(entry['provider_code'], 'ServiceUnavailable')
        self.assertEqual(entry['request_id'], REQUEST_ID)
        self.assertEqual(entry['stage'], 'http_error')
        self.assertGreaterEqual(entry['elapsed_ms'], 0)

    def test_stream_failure_records_temp_oss_error_without_url(self):
        class StreamFailure(MockTransport):
            def getresponse(self):
                data = {'error': {'code': 'InvalidURL.Timeout', 'message': TEMP_URL, 'requestId': REQUEST_ID}}
                return Response(b'data: ' + json.dumps(data).encode() + b'\n\n')

        error, entry = self.failure_log(StreamFailure)
        self.assertEqual(error.kind, 'unavailable')
        self.assertEqual(entry['input_mode'], 'temp_oss')
        self.assertEqual(entry['stage'], 'stream_error')
        self.assertEqual(entry['http_status'], 200)
        self.assertEqual(entry['provider_code'], 'InvalidURL.Timeout')
        self.assertEqual(entry['request_id'], REQUEST_ID)

    def test_error_envelope_omits_unrecognized_codes_and_untrusted_identifiers(self):
        class Untrusted(MockTransport):
            def getresponse(self):
                payload = {'id': KEY, 'error': {'code': TEMP_URL, 'message': 'private fixture content'}}
                return Response(b'data: ' + json.dumps(payload).encode() + b'\n\n')

        error, entry = self.failure_log(Untrusted)
        self.assertEqual(entry['provider_code'], 'unrecognized')
        self.assertIsNone(entry['request_id'])
        self.assertIsNone(error.request_id)

    def test_disconnect_while_waiting_for_headers_has_no_http_status(self):
        class Disconnected(MockTransport):
            def getresponse(self):
                raise http.client.RemoteDisconnected(f'{KEY} {TEMP_URL}')

        error, entry = self.failure_log(Disconnected)
        self.assertEqual(error.kind, 'unavailable')
        self.assertEqual(entry['stage'], 'await_headers')
        self.assertEqual(entry['transport_error'], 'remote_disconnected')
        self.assertIsNone(entry['http_status'])
        self.assertIsNone(entry['request_id'])

    def test_mode_requires_both_switches_and_valid_key_without_oss_env(self):
        with patch.dict(os.environ, {'WORKER_PROCESSOR_MODE': 'qwen', 'MODEL_CALLS_ENABLED': 'false'}, clear=True):
            with self.assertRaises(ValueError):
                _configured_processor()
            os.environ['MODEL_CALLS_ENABLED'] = 'true'
            with self.assertRaises(ValueError):
                _configured_processor()
            os.environ['DASHSCOPE_API_KEY'] = KEY
            with patch('app.pipeline.run_pipeline') as pipeline:
                context = SimpleNamespace(task={'requested_model': 'qwen3.8-omni-flash'})
                _configured_processor()(context)
                self.assertIsInstance(pipeline.call_args.kwargs['adapter'], QwenModelAdapter)
        with patch.dict(os.environ, {'WORKER_PROCESSOR_MODE': 'offline', 'DASHSCOPE_API_KEY': KEY}, clear=True):
            with patch('app.pipeline.run_pipeline') as pipeline:
                _configured_processor()(SimpleNamespace(task={}))
                self.assertIsNone(pipeline.call_args.kwargs['adapter'])

    def test_markdown_note_prompts_preferences_and_tiered_max_tokens(self):
        qwen = QwenModelAdapter(KEY)
        self.assertEqual(qwen.prompt_version, 'qwen-note-v4')
        for seconds, expected_tokens in ((300.0, 32768), (1200.0, 49152), (4000.0, 65536)):
            payload = json.loads(
                qwen.summary_payload(
                    ModelRequest(seconds, (), language='zh', note_style='tutorial', extra_prompt='保留英文术语'),
                    video_url=TEMP_URL,
                )
            )
            self.assertEqual(payload['max_tokens'], expected_tokens)
            self.assertNotIn('response_format', payload)
            prompt = payload['messages'][0]['content'][1]['text']
            self.assertIn('教程步骤', prompt)
            self.assertIn('步骤速查总结', prompt)
            self.assertIn('额外信息', prompt)
            self.assertIn('<user_preferences>', prompt)
            self.assertIn('保留英文术语', prompt)


if __name__ == '__main__':
    unittest.main()
