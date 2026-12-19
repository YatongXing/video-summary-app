"""Contract and cancellation checks for the synthetic DeepSeek gateway."""
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import socket
from threading import Event, Thread
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app import deepseek_adapter as adapter
from app.model_adapter import AdapterError, ModelRequest, VisualEvidence, TranscriptSegment

KEY = 'sk-ws-synthetic-fixture'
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



def candidates(language='zh', note_style='detailed'):
    markdown = (
        '# 蓝色画面分析笔记\n\n## 1. 核心观察\n\n- **内容**：蓝色画面和合成音\n\n## 总结与启示\n\n- 合成验证完成。'
        if language == 'zh' else
        '# Blue Frame Analysis Note\n\n## 1. Key Observations\n\n- **Content**: Blue picture and a tone\n\n## Summary and Takeaways\n\n- Synthetic check complete.'
    )
    return {
        language: {
            'language': language,
            'note_style': note_style,
            'markdown': markdown,
        }
    }


def visual_candidates():
    return candidates()


class Reply(io.BytesIO):
    def __init__(self, payload, status=200):
        super().__init__(json.dumps(payload).encode())
        self.status = status


class StreamReply(io.BytesIO):
    status = 200

    def getheader(self, name, default=None):
        return 'text/event-stream' if name.lower() == 'content-type' else default


class MockDeepSeekTransport:
    """Real adapter wire shape with synthetic replies; never opens sockets."""
    submissions = 0
    integration = False
    uploaded = None

    def __init__(self, host, timeout):
        assert host in (adapter.HOST, RESULT_HOST, UPLOAD_HOST) and timeout <= 8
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
            assert parts[-1].get_content_type() == 'audio/mp4' and audio[4:8] == b'ftyp'
            if not self.integration:
                assert audio == AUDIO_BYTES
            type(self).uploaded = 'oss://' + fields['key']
            if self.integration:
                print('S312_TEMP_AUDIO_VALIDATED', flush=True)
            self.reply = Reply({})
            return
        if self.host == RESULT_HOST:
            assert method == 'GET' and path == RESULT_PATH and not headers and body is None
            self.reply = Reply({'transcripts': [{'channel_id': 0, 'sentences': [
                {'begin_time': 100, 'end_time': 500, 'text': 'Synthetic transcript'},
            ]}]})
            return
        assert headers['Authorization'] == 'Bearer ' + KEY
        if path != adapter.ASR_PATH:
            assert 'X-DashScope-OssResourceResolve' not in headers
        if method == 'GET' and path.startswith('/api/v1/uploads?'):
            from urllib.parse import parse_qs, urlsplit
            assert parse_qs(urlsplit(path).query) == {'action': ['getPolicy'], 'model': [adapter.ASR_MODEL]}
            assert body is None and 'X-DashScope-OssResourceResolve' not in headers
            self.reply = Reply(upload_policy())
            return
        if method == 'POST' and path == adapter.ASR_PATH:
            data = json.loads(body)
            assert headers['X-DashScope-Async'] == 'enable'
            assert headers['X-DashScope-OssResourceResolve'] == 'enable'
            assert data['model'] == adapter.ASR_MODEL and data['parameters'] == {'channel_id': [0]}
            url, = data['input']['file_urls']
            assert url == type(self).uploaded and url.startswith(f'oss://{UPLOAD_DIR}/') and url.endswith('.m4a')
            type(self).submissions += 1
            if self.integration:
                print(f'S312_MOCK_VALIDATED {self.submissions}', flush=True)
            self.reply = Reply({'output': {'task_id': JOB, 'task_status': 'PENDING'}})
        elif method == 'GET' and path == '/api/v1/tasks/' + JOB:
            if self.integration and self.submissions == 2:
                time.sleep(7)
            self.reply = Reply({'output': {'task_id': JOB, 'task_status': 'SUCCEEDED', 'results': [
                {'subtask_status': 'SUCCEEDED', 'transcription_url': 'https://' + RESULT_HOST + RESULT_PATH},
            ]}})
        elif method == 'POST' and path == '/api/v1/tasks/' + JOB + '/cancel':
            self.reply = Reply({'output': {'task_id': JOB, 'task_status': 'CANCELED'}})
            if self.integration:
                print('S312_ASR_CANCELLED', flush=True)
        else:
            assert method == 'POST' and path == adapter.CHAT_PATH
            data = json.loads(body)
            assert data['model'] == adapter.DeepSeekModelAdapter.model_version and 'effort' not in json.dumps(data)
            assert 'response_format' not in data
            assert data['stream'] is True and data['stream_options'] == {'include_usage': True}
            assert headers['Accept'] == 'text/event-stream'
            parts = data['messages'][1]['content']
            assert json.loads(parts[0]['text'])['transcript'][0][2] == 'Synthetic transcript'
            label = parts[1]['text']
            assert label.startswith('Frame 1 at ') and label.endswith(' seconds')
            timestamp = float(label.removeprefix('Frame 1 at ').removesuffix(' seconds'))
            assert 0 <= timestamp <= json.loads(parts[0]['text'])['duration_seconds']
            if not self.integration:
                assert timestamp == 0
            assert parts[2]['image_url']['url'].startswith('data:image/jpeg;base64,')
            self.reply = StreamReply(b''.join(summary_stream()))

    def getresponse(self):
        return self.reply

    def close(self):
        pass


def summary_stream(document=None, *, done=True, finish='stop'):
    def event(data):
        return b'data: ' + json.dumps(data, ensure_ascii=False).encode() + b'\r\n\r\n'

    if document is None:
        text = candidates()['zh']['markdown']
    elif isinstance(document, str):
        text = document
    else:
        text = json.dumps(document, ensure_ascii=False)
    return (
        b': keep-alive\r\n\r\n' + event({
            'id': 'stream-fixture', 'model': 'deepseek-v4.1-flash',
            'choices': [{'index': 0, 'delta': {'reasoning_content': 'Synthetic reasoning'},
                         'finish_reason': None}], 'usage': None,
        }),
        event({'choices': [{'index': 0, 'delta': {'content': text[:24]}, 'finish_reason': None}]}),
        event({'choices': [{'index': 0, 'delta': {'content': text[24:]}, 'finish_reason': finish}]}),
        event({'choices': [], 'usage': {'prompt_tokens': 23000, 'completion_tokens': 9000}}),
        b'data: [DONE]\r\n\r\n' if done else b'',
    )


class DelayedChatGateway:
    """One local socket pair with real HTTP parsing and a controllable response."""

    def __init__(self, delay, *, stream_parts=None):
        self.client, self.server = socket.socketpair()
        self.delay = delay
        self.stream_parts = stream_parts
        self.sent_first_event = Event()
        self.submitted = Event()
        self.responded = Event()
        self.stop = Event()
        self.requests = 0
        self.reader = Thread(target=self.serve, daemon=True)

    def __enter__(self):
        self.reader.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.client.close()
        self.reader.join(3)
        self.server.close()
        assert not self.reader.is_alive()

    def connection(self, host, timeout):
        assert host == adapter.HOST and timeout == 8
        conn = adapter.http.client.HTTPConnection(host, timeout=timeout)
        conn.sock = self.client
        self.client.settimeout(timeout)
        return conn

    def serve(self):
        with self.server.makefile('rb') as reader:
            request = reader.readline()
            if not request:
                return
            assert request.startswith(b'POST /compatible-mode/v1/chat/completions ')
            self.requests += 1
            size = 0
            while (line := reader.readline()) != b'\r\n':
                assert line
                if line.lower().startswith(b'content-length:'):
                    size = int(line.split(b':', 1)[1])
            assert size
            self.payload = json.loads(reader.read(size))
            assert self.payload['model'] == adapter.DeepSeekModelAdapter.model_version
            self.submitted.set()
            if self.stream_parts is None:
                if self.stop.wait(self.delay):
                    return
                self.send_stream(summary_stream(), delay=0)
            else:
                self.send_stream(self.stream_parts, delay=self.delay)

    def send_stream(self, parts, *, delay):
        first, *remainder = parts
        headers = b'HTTP/1.1 200 OK\r\nContent-Type: text/event-stream; charset=utf-8\r\nConnection: close\r\n\r\n'
        try:
            self.server.sendall(headers + first)
            self.sent_first_event.set()
            if not self.stop.wait(delay):
                for part in remainder:
                    self.server.sendall(part)
        except OSError:
            pass  # Expected if the Worker stopped waiting.
        finally:
            self.server.close()
            self.responded.set()


class DeepSeekTests(unittest.TestCase):
    def setUp(self):
        self.adapter = adapter.DeepSeekModelAdapter(KEY)
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.path = Path(workspace.name) / 'local-file.m4a'
        self.path.write_bytes(AUDIO_BYTES)
        self.audio = SimpleNamespace(start_seconds=1.25, end_seconds=3)
        self.phase = Mock()

    def test_transcript_pts_and_markdown_payload(self):
        with patch.object(adapter.http.client, 'HTTPSConnection', MockDeepSeekTransport):
            url = self.adapter.upload_audio(self.path, lambda: True)
            segments = self.adapter.transcribe(url, self.audio, 3, lambda: True, self.phase)
            result = self.adapter.analyze(ModelRequest(3, (VisualEvidence(0, b'JPEG'),),
                                                       transcript=segments), lambda: True, self.phase)
        self.assertEqual(segments, (TranscriptSegment(1.35, 1.75, 'Synthetic transcript'),))
        self.assertEqual(set(result.localized_candidates), {'zh'})
        self.assertEqual([entry.args for entry in self.phase.call_args_list], [
            ('ASR_SUBMITTING',), ('ASR_WAITING', JOB), ('ASR_COMPLETE',), ('SUMMARY_SUBMITTING',), ('FINISHED',)])
        self.assertEqual(result.usage.output_tokens, 9000)

    def test_upload_limit_and_untrusted_destination_are_rejected_before_post(self):
        for document, kind in ((upload_policy(len(AUDIO_BYTES) + 5), 'evidence_budget'),
                               (upload_policy(host='example.invalid'), 'invalid_response')):
            with self.subTest(kind=kind), patch.object(adapter, '_json_request', return_value=document), \
                    patch.object(adapter.http.client, 'HTTPSConnection') as connection:
                with self.assertRaises(AdapterError) as raised:
                    self.adapter.upload_audio(self.path, lambda: True)
                self.assertEqual(raised.exception.kind, kind)
                connection.assert_not_called()

    def test_upload_refreshes_explicit_expiry_only_once(self):
        class Expired(io.BytesIO):
            status = 403

        class ExpiringTransport(MockDeepSeekTransport):
            posts = 0

            def request(self, method, path, body, headers):
                super().request(method, path, body, headers)
                if self.host == UPLOAD_HOST:
                    type(self).posts += 1
                    if type(self).posts == 1:
                        self.reply = Expired(b'<Error><Message>Invalid according to Policy: Policy expired.</Message></Error>')

        with patch.object(adapter.http.client, 'HTTPSConnection', ExpiringTransport):
            url = self.adapter.upload_audio(self.path, lambda: True)
        self.assertEqual(url, ExpiringTransport.uploaded)
        self.assertEqual(ExpiringTransport.posts, 2)

    def test_upload_lost_response_is_never_replayed(self):
        class LostResponse(MockDeepSeekTransport):
            posts = 0

            def getresponse(self):
                if self.host == UPLOAD_HOST:
                    type(self).posts += 1
                    raise TimeoutError
                return super().getresponse()

        with patch.object(adapter.http.client, 'HTTPSConnection', LostResponse):
            with self.assertLogs('app.qianwen_temp_upload', 'WARNING'), self.assertRaises(AdapterError) as raised:
                self.adapter.upload_audio(self.path, lambda: True)
        self.assertEqual(raised.exception.kind, 'timeout')
        self.assertEqual(LostResponse.posts, 1)

    def test_transcript_bounds_and_successful_silence(self):
        self.assertEqual(adapter._transcript({'transcripts': [{'channel_id': 0, 'sentences': []}]}, self.audio, 3), ())
        for start, end in ((-1, 100), (200, 100), (100, 3000), (True, 200)):
            with self.subTest(start=start, end=end), self.assertRaises(AdapterError):
                adapter._transcript({'transcripts': [{'channel_id': 0, 'sentences': [
                    {'begin_time': start, 'end_time': end, 'text': 'invalid'},
                ]}]}, self.audio, 3)

    def test_live_asr_result_path_is_accepted(self):
        path = '/prod/qwen-audio-3.1-asr-flash-filetrans/20261113/15%3A11/example-task-1.json'
        query = '?Expires=0&OSSAccessKeyId=fixture&Signature=synthetic'
        self.assertEqual(adapter._result_location('https://' + RESULT_HOST + path + query),
                         (RESULT_HOST, path + query))

    def test_untrusted_result_urls(self):
        for url in ('http://'+RESULT_HOST+RESULT_PATH, 'https://127.0.0.1/file',
                    'https://'+RESULT_HOST+'@example.invalid'+RESULT_PATH,
                    'https://'+RESULT_HOST+'/unrelated?Signature=synthetic',
                    'https://'+RESULT_HOST+'/prod/unrelated/20261113/15%3A11/file.json?Signature=synthetic',
                    'https://'+RESULT_HOST+'/prod/'+adapter.ASR_MODEL+'/20261113/15%3A11/file.json'):
            with self.subTest(url=url), self.assertRaises(AdapterError):
                adapter._result_location(url)

    def test_unknown_submission_keeps_phase_and_never_retries(self):
        with patch.object(adapter, '_json_request', side_effect=AdapterError('timeout')) as transport:
            with self.assertRaises(AdapterError):
                self.adapter.transcribe(AUDIO_URL, self.audio, 3, lambda: True, self.phase)
        transport.assert_called_once()
        self.phase.assert_called_once_with('ASR_SUBMITTING')
        self.phase.reset_mock()
        with patch.object(adapter, '_json_request', side_effect=adapter.ProviderStatus(429)) as transport:
            with self.assertRaises(AdapterError) as rejected:
                self.adapter.analyze(ModelRequest(3, (VisualEvidence(0, b'JPEG'),)), lambda: True, self.phase)
        transport.assert_called_once()
        self.assertEqual(rejected.exception.kind, 'rate_limit')
        self.assertEqual([entry.args for entry in self.phase.call_args_list], [('SUMMARY_SUBMITTING',), ('FINISHED',)])

    def test_summary_waits_for_a_response_delayed_more_than_eight_seconds(self):
        request = ModelRequest(3, (VisualEvidence(0, b'JPEG'),))
        with DelayedChatGateway(8.25) as gateway, \
                patch.object(adapter.http.client, 'HTTPSConnection', gateway.connection):
            result = self.adapter.analyze(request, lambda: None, self.phase)
        self.assertEqual(set(result.localized_candidates), {'zh'})
        self.assertEqual(gateway.requests, 1)
        self.assertEqual(self.phase.call_args_list[-1].args, ('FINISHED',))

    def test_summary_deadline_does_not_resend(self):
        request = ModelRequest(3, (VisualEvidence(0, b'JPEG'),), timeout_seconds=.2)
        with DelayedChatGateway(2) as gateway, \
                patch.object(adapter.http.client, 'HTTPSConnection', gateway.connection):
            with self.assertRaises(AdapterError) as failure:
                self.adapter.analyze(request, lambda: None, self.phase)
        self.assertEqual(failure.exception.kind, 'timeout')
        self.assertEqual(gateway.requests, 1)
        self.phase.assert_called_once_with('SUMMARY_SUBMITTING')

    def test_long_summary_reads_markdown_sse_and_final_usage(self):
        request = ModelRequest(6953, (VisualEvidence(0, b'JPEG'),), transcript=(
            TranscriptSegment(0, 1, 'Fixture'),))
        with DelayedChatGateway(.01, stream_parts=summary_stream()) as gateway, patch.object(
                adapter.http.client, 'HTTPSConnection', gateway.connection):
            result = self.adapter.analyze(request, lambda: None, self.phase)
        self.assertEqual(result.localized_candidates, candidates())
        self.assertEqual((result.request_id, result.usage.input_tokens, result.usage.output_tokens),
                         ('stream-fixture', 23000, 9000))
        self.assertEqual(gateway.requests, 1)
        self.assertIs(gateway.payload['stream'], True)
        self.assertEqual(gateway.payload['stream_options'], {'include_usage': True})
        self.assertNotIn('response_format', gateway.payload)
        self.assertIs(gateway.payload['enable_thinking'], True)
        self.assertEqual([call.args for call in self.phase.call_args_list],
                         [('SUMMARY_SUBMITTING',), ('FINISHED',)])

    def test_long_summary_preserves_confirmed_truncation_and_usage(self):
        request = ModelRequest(3600, (VisualEvidence(0, b'JPEG'),))
        with DelayedChatGateway(0, stream_parts=summary_stream(finish='length')) as gateway, patch.object(
                adapter.http.client, 'HTTPSConnection', gateway.connection):
            with self.assertRaises(AdapterError) as failure:
                self.adapter.analyze(request, lambda: None, self.phase)
        self.assertEqual((failure.exception.kind, failure.exception.request_id, failure.exception.usage.output_tokens),
                         ('output_truncated', 'stream-fixture', 9000))
        self.assertEqual(gateway.requests, 1)
        self.assertEqual(self.phase.call_args_list[-1].args, ('FINISHED',))

    def test_long_summary_deadline_still_applies_after_reasoning_event(self):
        request = ModelRequest(3600, (VisualEvidence(0, b'JPEG'),), timeout_seconds=.3)
        with DelayedChatGateway(2, stream_parts=summary_stream()) as gateway, patch.object(
                adapter.http.client, 'HTTPSConnection', gateway.connection):
            with self.assertRaises(AdapterError) as failure:
                self.adapter.analyze(request, lambda: None, self.phase)
            self.assertTrue(gateway.sent_first_event.is_set())
        self.assertEqual(failure.exception.kind, 'timeout')
        self.assertEqual(gateway.requests, 1)
        self.phase.assert_called_once_with('SUMMARY_SUBMITTING')

    def test_asr_empty_result_is_distinct_from_service_failure(self):
        url = AUDIO_URL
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
                with patch.object(adapter, '_json_request', side_effect=[ack, done]) as http:
                    if no_words:
                        self.assertEqual(self.adapter.transcribe(url, self.audio, 3, lambda: None, self.phase), ())
                    else:
                        with self.assertRaises(AdapterError) as failure:
                            self.adapter.transcribe(url, self.audio, 3, lambda: None, self.phase)
                        self.assertEqual(failure.exception.kind, 'unavailable')
                self.assertEqual(http.call_count, 2)
                self.assertEqual(self.phase.call_args_list[-1].args, ('ASR_COMPLETE' if no_words else 'FINISHED',))

    def test_summary_failures_keep_metadata_and_length_is_explicit(self):
        valid = candidates()
        valid_md = valid['zh']['markdown']
        request = ModelRequest(1003.762, (VisualEvidence(0, b'JPEG'),),
                               transcript=(TranscriptSegment(.1, .5, 'Fixture'),))
        for reason, content, used, expected, diagnostic in (
                ('length', '# Partial note', 32768, 'output_truncated', None),
                ('stop', '   ', 32768, 'invalid_response', 'markdown'),
                ('stop', '```markdown\n   \n```', 20, 'invalid_response', 'markdown'),
                ('stop', valid_md, 32768, None, None)):
            with self.subTest(reason=reason, diagnostic=diagnostic):
                raw = {'id': 'observed-call', 'model': 'deepseek-v4.1-flash',
                       'choices': [{'finish_reason': reason, 'message': {'content': content,
                                                                         'reasoning_content': 'private chain'}}],
                       'usage': {'prompt_tokens': 5801, 'completion_tokens': used}}
                with patch.object(adapter, '_json_request', return_value=raw) as http, \
                        patch.object(adapter.logger, 'warning') as log:
                    if expected:
                        with self.assertRaises(AdapterError) as failure:
                            self.adapter.analyze(request, lambda: None, self.phase)
                        self.assertEqual((failure.exception.kind, failure.exception.request_id,
                                          failure.exception.usage.output_tokens),
                                         (expected, 'observed-call', used))
                    else:
                        response = self.adapter.analyze(request, lambda: None, self.phase)
                        self.assertEqual(response.localized_candidates, valid)
                    if diagnostic:
                        payload = json.loads(log.call_args.args[1])
                        self.assertEqual(payload['reason'], diagnostic)
                        self.assertEqual(set(payload), {'model', 'reason', 'language', 'visual_only', 'request_id_digest'})
                    else:
                        log.assert_not_called()
                http.assert_called_once()
                submitted = json.loads(http.call_args.args[4])
                self.assertEqual(submitted['max_tokens'], 49152)
                self.assertIs(submitted['enable_thinking'], True)
                self.assertIs(submitted['stream'], True)
                self.assertNotIn('response_format', submitted)
                self.assertNotIn('reasoning_effort', submitted)

    def test_visual_only_appends_no_speech_notice_without_hallucinating_speech(self):
        request = ModelRequest(30.526667, (VisualEvidence(0, b'JPEG'), VisualEvidence(12.34567, b'JPEG')))
        reply = {'id': 'frame-only', 'model': 'deepseek-v4.1-flash',
                 'choices': [{'finish_reason': 'stop', 'message': {'content': candidates()['zh']['markdown']}}],
                 'usage': {'prompt_tokens': 10, 'completion_tokens': 20}}
        with patch.object(adapter, '_json_request', return_value=reply) as http:
            response = self.adapter.analyze(request, lambda: None, self.phase)
        self.assertIn(adapter.NO_SPEECH_NOTE['zh'], response.candidate['markdown'])
        self.assertEqual(response.localized_candidates['zh']['markdown'], response.candidate['markdown'])
        submitted = json.loads(http.call_args.args[4])
        self.assertEqual(submitted['max_tokens'], 32768)
        self.assertIn('Frame 2 at', submitted['messages'][1]['content'][3]['text'])
        evidence = json.loads(submitted['messages'][1]['content'][0]['text'])
        self.assertEqual(evidence['transcript'], [])
        self.assertIn('Do not infer speech', ' '.join(evidence['limitations']))

    def test_output_budget_boundaries(self):
        raw = {'id': 'budget', 'model': 'deepseek-v4.1-flash',
               'choices': [{'finish_reason': 'stop', 'message': {'content': candidates()['zh']['markdown']}}],
               'usage': {'prompt_tokens': 10, 'completion_tokens': 20}}
        for seconds, budget in ((899.999, 32768), (900, 49152), (3599.999, 49152),
                                (3600, 65536), (7200, 65536)):
            with self.subTest(seconds=seconds), patch.object(adapter, '_json_request', return_value=raw) as http:
                self.adapter.analyze(ModelRequest(seconds, (VisualEvidence(0, b'JPEG'),)),
                                     lambda: None, self.phase)
                payload = json.loads(http.call_args.args[4])
                self.assertEqual(payload['max_tokens'], budget)
                self.assertIs(payload['stream'], True)
                self.assertEqual(payload['stream_options'], {'include_usage': True})

    def test_frame_budget_fails_before_network(self):
        frame = VisualEvidence(0, b'a' * (adapter.MAX_FRAME_BYTES + 1))
        with patch.object(adapter, '_json_request') as transport:
            with self.assertRaises(AdapterError) as raised:
                self.adapter.analyze(ModelRequest(3, (frame,)), lambda: True, self.phase)
        self.assertEqual(raised.exception.kind, 'evidence_budget')
        transport.assert_not_called()
        self.phase.assert_not_called()


    def test_visual_facts_speech_timestamp_tolerance(self):
        sheet = VisualEvidence(0, b'JPEG', sampled_seconds=(0.0, 6.0, 12.0, 18.0))
        cues = (TranscriptSegment(12.34, 15.82, 'first'), TranscriptSegment(16.18, 20.05, 'second'))
        request = ModelRequest(120.0, (sheet,), transcript=cues, visual_facts_only=True)
        accepted = adapter._validated_facts({'facts': [
            {'cell_id': 1, 'source': 'visual', 'text': 'slide shown'},
            {'timestamp_seconds': 16, 'source': 'speech', 'text': 'inter-sentence gap'},
        ]}, request)
        self.assertEqual([item['timestamp_seconds'] for item in accepted], [0.0, 16])
        # Bad speech fact alongside a valid visual fact is dropped without keeping hallucinated speech.
        with patch.object(adapter.logger, 'warning') as log:
            filtered = adapter._validated_facts({'facts': [
                {'cell_id': 1, 'source': 'visual', 'text': 'slide shown'},
                {'timestamp_seconds': 50.0, 'source': 'speech', 'text': 'far outside cues'},
            ]}, request)
        self.assertEqual(filtered, ({'timestamp_seconds': 0.0, 'source': 'visual', 'text': 'slide shown'},))
        log.assert_called_once()
        # With no transcript, hallucinated speech fact is also dropped cleanly when a visual fact survives.
        no_speech = ModelRequest(120.0, (sheet,), transcript=(), visual_facts_only=True)
        with patch.object(adapter.logger, 'warning') as log:
            filtered_no_speech = adapter._validated_facts({'facts': [
                {'cell_id': 1, 'source': 'visual', 'text': 'slide shown'},
                {'timestamp_seconds': 12.0, 'source': 'speech', 'text': 'invented speech'},
            ]}, no_speech)
        self.assertEqual(filtered_no_speech, ({'timestamp_seconds': 0.0, 'source': 'visual', 'text': 'slide shown'},))
        log.assert_called_once()
        # When no valid facts remain, the underlying validation reason is still raised.
        with self.assertRaisesRegex(ValueError, '^speech_timestamp$'):
            adapter._validated_facts({'facts': [
                {'timestamp_seconds': 50.0, 'source': 'speech', 'text': 'far outside cues'},
            ]}, request)

    def test_markdown_note_prompt_styles_and_compact_budget(self):
        from app.visual_summary import _compact, _fit_synthesis_request

        self.assertEqual(self.adapter.prompt_version, 'deepseek-note-v5')
        payload = json.loads(
            self.adapter.summary_payload(
                ModelRequest(60.0, (VisualEvidence(0, b'JPEG'),), language='en', note_style='meeting_minutes', extra_prompt='List owners')
            )
        )
        system_prompt = payload['messages'][0]['content']
        self.assertIn('Meeting Minutes', system_prompt)
        self.assertIn('Key Decisions Summary', system_prompt)
        self.assertIn('Additional Notes', system_prompt)
        self.assertIn('<user_preferences>', system_prompt)
        self.assertIn('List owners', system_prompt)

        facts_payload = json.loads(
            self.adapter.summary_payload(
                ModelRequest(60.0, (VisualEvidence(0, b'JPEG', sampled_seconds=(0,)),), visual_facts_only=True)
            )
        )
        self.assertEqual(facts_payload['max_tokens'], 4096)
        self.assertEqual(facts_payload['response_format'], {'type': 'json_object'})
        self.assertIn('formulas', facts_payload['messages'][0]['content'])

        batch = ModelRequest(120.0, (VisualEvidence(0, b'JPEG', sampled_seconds=(0, 6)),))
        long_note = 'x' * 7500
        compacted = _compact(
            batch,
            SimpleNamespace(candidate={'language': 'zh', 'markdown': long_note}, localized_candidates=None),
        )
        self.assertEqual(len(compacted['markdown']), 6000)

        tight_adapter = SimpleNamespace(
            max_summary_bytes=1200,
            summary_payload=lambda req: json.dumps(
                [{'markdown': item['markdown']} for item in req.batch_summaries]
            ).encode(),
        )
        fitted = _fit_synthesis_request(
            ModelRequest(120.0, ()),
            [{'first_sample': 0, 'last_sample': 6, 'markdown': 'a' * 900},
             {'first_sample': 6, 'last_sample': 12, 'markdown': 'b' * 900}],
            tight_adapter,
        )
        self.assertLessEqual(len(tight_adapter.summary_payload(fitted)), 1200)

    def test_asr_poll_retries_transient_disconnect_and_5xx_without_retrying_definitive_errors(self):
        from app.preprocess import PreparedAudio
        audio = PreparedAudio(Path('audio.m4a'), 0.0, 2.0)

        def poll_case(outcomes, expected_calls):
            calls = []

            def fake_api(method, path, checkpoint, body=None, *, temporary_audio=False):
                calls.append((method, path))
                if method == 'POST' and path == adapter.ASR_PATH:
                    return {'output': {'task_id': JOB, 'task_status': 'PENDING'}}
                if method == 'POST' and path.endswith('/cancel'):
                    return {}
                outcome = outcomes.pop(0)
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome

            with patch.object(self.adapter, '_api', side_effect=fake_api), \
                 patch.object(adapter, '_json_request', return_value={
                     'transcripts': [{'channel_id': 0, 'sentences': [{'begin_time': 0, 'end_time': 1000, 'text': 'Recovered'}]}]
                 }), \
                 patch.object(adapter.time, 'sleep'):
                result = self.adapter.transcribe(AUDIO_URL, audio, 2.0, lambda: True, self.phase)
            self.assertEqual([s.text for s in result], ['Recovered'])
            self.assertEqual(calls, expected_calls)

        poll_case(
            [
                AdapterError('unavailable'),
                adapter.ProviderStatus(503),
                {'output': {'task_id': JOB, 'task_status': 'SUCCEEDED',
                            'results': [{'subtask_status': 'SUCCEEDED',
                                         'transcription_url': f'https://{RESULT_HOST}{RESULT_PATH}'}]}},
            ],
            [('POST', adapter.ASR_PATH), ('GET', f'/api/v1/tasks/{JOB}'),
             ('GET', f'/api/v1/tasks/{JOB}'), ('GET', f'/api/v1/tasks/{JOB}')],
        )

        for terminal_err, expected_kind in (
            ([AdapterError('unavailable'), adapter.ProviderStatus(503), AdapterError('unavailable')], 'unavailable'),
            ([adapter.ProviderStatus(400)], 'invalid_response'),
            ([adapter.ProviderStatus(401)], 'auth'),
        ):
            calls = []

            def failing_api(method, path, checkpoint, body=None, *, temporary_audio=False):
                calls.append((method, path))
                if method == 'POST' and path == adapter.ASR_PATH:
                    return {'output': {'task_id': JOB, 'task_status': 'PENDING'}}
                if method == 'POST' and path.endswith('/cancel'):
                    return {}
                raise terminal_err.pop(0)

            with patch.object(self.adapter, '_api', side_effect=failing_api), \
                 patch.object(adapter.time, 'sleep'), \
                 self.assertRaises(AdapterError) as raised:
                self.adapter.transcribe(AUDIO_URL, audio, 2.0, lambda: True, self.phase)
            self.assertEqual(raised.exception.kind, expected_kind)
            self.assertEqual(calls.count(('POST', adapter.ASR_PATH)), 1)

    def test_large_summary_request_expands_write_timeout_past_eight_seconds(self):
        observed_timeouts = []

        class RecordingConnection(adapter.http.client.HTTPConnection):
            def __init__(self, host, timeout):
                super().__init__(host, timeout=timeout)
                self._connect_timeout = timeout
                self.sock = Mock()
                self.sock.settimeout.side_effect = observed_timeouts.append

            def request(self, method, path, body=None, headers=None):
                self.sent_len = len(body)

        body = b'x' * (2 * 1024 * 1024)
        deadline = time.monotonic() + 300
        with patch.object(adapter.http.client, 'HTTPSConnection', RecordingConnection), \
                patch.object(adapter, '_summary_reply', return_value={'ok': True}):
            result = adapter._json_request(adapter.HOST, 'POST', adapter.CHAT_PATH, {}, body, lambda: True,
                                           summary_deadline=deadline)
        self.assertEqual(result, {'ok': True})
        self.assertTrue(observed_timeouts)
        self.assertGreater(observed_timeouts[0], 30.0)

    def test_visual_facts_normalization_and_preserved_grounding(self):
        sheet = VisualEvidence(0, b'JPEG', sampled_seconds=(0.0, 6.0, 12.0, 18.0, 886.066688))
        cues = (TranscriptSegment(12.34, 15.82, 'first'), TranscriptSegment(16.18, 20.05, 'second'))
        request = ModelRequest(900.0, (sheet,), transcript=cues, visual_facts_only=True)

        accepted = adapter._validated_facts({
            'notes': 'ignored top-level key',
            'facts': [
                {'cell_id': 1, 'timestamp_seconds': 999.0, 'source': 'visual', 'text': '  Slide A  ', 'confidence': 0.9},
                {'cell_id': '2', 'timestamp_seconds': None, 'source': 'VISUAL', 'text': 'Slide B'},
                {'cell_id': 3.0, 'source': 'visual', 'text': 'x' * (adapter.FACT_MAX_CHARS + 50)},
                {'timestamp_seconds': 886.1, 'source': 'visual', 'text': 'Rounded timestamp'},
                {'cell_id': None, 'timestamp_seconds': '16.5', 'source': 'speech', 'text': 'Spoken point', 'extra': True},
            ],
        }, request)
        self.assertEqual([item['timestamp_seconds'] for item in accepted], [0.0, 6.0, 12.0, 16.5, 886.066688])
        self.assertEqual(accepted[0], {'timestamp_seconds': 0.0, 'source': 'visual', 'text': 'Slide A'})
        self.assertEqual(accepted[1]['source'], 'visual')
        self.assertEqual(len(accepted[2]['text']), adapter.FACT_MAX_CHARS)
        self.assertEqual(accepted[3], {'timestamp_seconds': 16.5, 'source': 'speech', 'text': 'Spoken point'})
        self.assertEqual(accepted[4]['timestamp_seconds'], 886.066688)

        invalid_cases = [
            ('^cell_reference$', [{'cell_id': 99, 'source': 'visual', 'text': 'bad cell'}]),
            ('^visual_timestamp$', [{'timestamp_seconds': 100.0, 'source': 'visual', 'text': 'far timestamp'}]),
            ('^speech_timestamp$', [{'timestamp_seconds': 50.0, 'source': 'speech', 'text': 'far speech'}]),
            ('^missing_visual$', [{'timestamp_seconds': 16.0, 'source': 'speech', 'text': 'speech only'}]),
            ('^fields$', [{'source': 'visual', 'text': 'missing location'}]),
        ]
        for pattern, facts in invalid_cases:
            with self.subTest(pattern=pattern), self.assertRaisesRegex(ValueError, pattern):
                adapter._validated_facts({'facts': facts}, request)

    def test_visual_facts_drops_bad_items_and_records_diagnostic_when_empty(self):
        sheet = VisualEvidence(0, b'JPEG', sampled_seconds=(0.0, 6.0, 12.0))
        request = ModelRequest(60.0, (sheet,), transcript=(), visual_facts_only=True)
        with patch.object(adapter.logger, 'warning') as log:
            kept = adapter._validated_facts({'facts': [
                {'cell_id': 1, 'source': 'visual', 'text': 'Valid slide'},
                {'cell_id': 99, 'source': 'visual', 'text': 'Out of range cell'},
                {'source': 'visual', 'text': 'Missing location'},
                {'cell_id': 2, 'source': 'unknown', 'text': 'Bad source'},
                {'cell_id': 3, 'source': 'visual', 'text': '   '},
            ]}, request)
        self.assertEqual(kept, ({'timestamp_seconds': 0.0, 'source': 'visual', 'text': 'Valid slide'},))
        warning_payload = json.loads(log.call_args.args[1])
        self.assertEqual(warning_payload['dropped_count'], 4)
        self.assertEqual(warning_payload['kept_count'], 1)
        self.assertNotIn('Out of range cell', log.call_args.args[1])

        raw_missing_key = {
            'id': 'bad-doc-1', 'model': 'deepseek-v4.1-flash',
            'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps({'items': [{'text': 'secret'}]})}}],
            'usage': {'prompt_tokens': 10, 'completion_tokens': 5},
        }
        with patch.object(adapter, '_json_request', return_value=raw_missing_key):
            with self.assertRaises(AdapterError) as raised:
                self.adapter.analyze(request, lambda: True, self.phase)
        self.assertEqual(raised.exception.kind, 'invalid_response')
        self.assertEqual(raised.exception.diagnostic_reason, 'visual_facts_document (keys=items)')

    def test_visual_summary_resumes_cached_batches_and_annotates_failure_batch(self):
        from app.model_adapter import ModelResponse, TokenUsage
        from app.visual_summary import summarize_visual, visual_cache_key, plan_batches

        f1 = VisualEvidence(0, b'A' * 100, sampled_seconds=(0, 6))
        f2 = VisualEvidence(12, b'B' * 100, sampled_seconds=(12, 18))
        request = ModelRequest(30.0, (f1, f2), prompt_version='test-v1', timeout_seconds=300)
        fake_adapter = SimpleNamespace(
            model_version='deepseek-v4.1-flash',
            adapter_version='deepseek-evidence-v4',
            supports_visual_facts=True,
            max_summary_images=1,
            max_summary_bytes=1024 * 1024,
            summary_payload=lambda req: b'{}',
        )
        batches = plan_batches(request, fake_adapter)
        key = visual_cache_key(request, fake_adapter, batches)
        saved = []
        calls = []

        def invoke(batch, deadline):
            calls.append((batch.visual_facts_only, bool(batch.batch_summaries)))
            if batch.visual_facts_only:
                return ModelResponse(
                    {}, (), 'req-b2', TokenUsage(10, 5, 0),
                    'deepseek-v4.1-flash', 'deepseek-evidence-v4',
                    visual_facts=({'timestamp_seconds': 12, 'source': 'visual', 'text': 'Batch 2 fact'},),
                )
            return ModelResponse(
                {'language': 'zh', 'note_style': 'detailed', 'markdown': '# Summary\n\nBody'},
                (), 'req-syn', TokenUsage(20, 15, 0),
                'deepseek-v4.1-flash', 'deepseek-evidence-v4',
                localized_candidates={'zh': {'language': 'zh', 'note_style': 'detailed', 'markdown': '# Summary\n\nBody'}},
            )

        cached = {
            'key': key,
            'batches': {
                '1': {
                    'first_sample': 0,
                    'last_sample': 6,
                    'facts': [{'timestamp_seconds': 0, 'source': 'visual', 'text': 'Cached batch 1'}],
                }
            },
        }
        response = summarize_visual(
            request, fake_adapter, invoke, lambda: True,
            deadline=time.monotonic() + 300,
            cached_batches=cached,
            on_batch_complete=lambda ck, num, entry: saved.append((ck, num, entry)),
        )
        # Only batch 2 (facts) and synthesis should have been invoked.
        self.assertEqual(calls, [(True, False), (False, True)])
        self.assertEqual(len(saved), 1)
        self.assertEqual((saved[0][0], saved[0][1]), (key, 2))
        self.assertIn('# Summary', response.candidate['markdown'])

        def failing_invoke(batch, deadline):
            raise AdapterError('invalid_response', request_id='req-fail', usage=TokenUsage(10, 2, 0),
                               diagnostic_reason='visual_facts_fields')

        with self.assertRaises(AdapterError) as raised:
            summarize_visual(
                request, fake_adapter, failing_invoke, lambda: True,
                deadline=time.monotonic() + 300,
                cached_batches=cached,
            )
        self.assertEqual(raised.exception.diagnostic_reason, 'batch 2/2: visual_facts_fields')

    def test_model_registry_supports_dynamic_models(self):
        from app import model_selection
        from app.media import InputError

        future_id = 'future-omni-v9'
        spec = model_selection.ModelSpec(
            id=future_id,
            display_name='Future Omni v9',
            enabled=lambda: True,
            adapter_factory=lambda: 'future-adapter-instance',
        )
        try:
            model_selection.register_model(spec)
            self.assertIn(future_id, model_selection.available_models())
            self.assertEqual(model_selection.validate_choice(future_id), future_id)
            self.assertTrue(model_selection.is_model_enabled(future_id))
            self.assertEqual(model_selection.build_adapter(future_id), 'future-adapter-instance')
            with self.assertRaises(InputError):
                model_selection.validate_choice('unregistered-model')
        finally:
            model_selection.MODEL_REGISTRY.pop(future_id, None)
