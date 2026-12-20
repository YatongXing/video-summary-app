"""Contract, streaming, URL parsing, and declarative config tests for OpenAICompatibleModelAdapter."""

import io
import json
import os
import socket
from threading import Event, Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app import http_transport, model_selection
from app import openai_compat_adapter as adapter
from app.dashscope_transport import CHAT_COMPLETIONS_PATH, DASHSCOPE_BASE_URL, DASHSCOPE_HOST, validate_dashscope_api_key
from app.media import InputError
from app.model_adapter import AdapterError, ModelRequest, ModelResponse, TokenUsage, TranscriptSegment, VisualEvidence
from app.worker import _configured_processor

KEY = 'sk-ws-synthetic-fixture'
MODEL = model_selection.QWEN_MODEL
DEFAULT_CHAT_MODEL = model_selection.DEEPSEEK_MODEL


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


def summary_stream(document=None, *, done=True, finish='stop', model='deepseek-v4.1-flash'):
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
            'id': 'stream-fixture', 'model': model,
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

    def __init__(self, delay, *, stream_parts=None, expected_model=DEFAULT_CHAT_MODEL):
        self.client, self.server = socket.socketpair()
        self.delay = delay
        self.stream_parts = stream_parts
        self.expected_model = expected_model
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
        assert host == DASHSCOPE_HOST and timeout == 8
        conn = http_transport.http.client.HTTPConnection(host, timeout=timeout)
        conn.sock = self.client
        self.client.settimeout(timeout)
        return conn

    def serve(self):
        with self.server.makefile('rb') as reader:
            request = reader.readline()
            if not request:
                return
            assert request.startswith(f'POST {CHAT_COMPLETIONS_PATH} '.encode())
            self.requests += 1
            size = 0
            while (line := reader.readline()) != b'\r\n':
                assert line
                if line.lower().startswith(b'content-length:'):
                    size = int(line.split(b':', 1)[1])
            assert size
            self.payload = json.loads(reader.read(size))
            if self.expected_model is not None:
                assert self.payload['model'] == self.expected_model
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


class OpenAICompatibleAdapterTests(unittest.TestCase):
    def setUp(self):
        self.adapter = adapter.OpenAICompatibleModelAdapter(
            KEY,
            model_version=DEFAULT_CHAT_MODEL,
            base_url=DASHSCOPE_BASE_URL,
            thinking_param='enable_thinking',
            api_key_validator=validate_dashscope_api_key,
        )
        self.phase = Mock()
        self.request = ModelRequest(
            3.0,
            (VisualEvidence(0.0, b'JPEG'),),
            transcript=(TranscriptSegment(0.1, 0.5, 'Synthetic cue'),),
        )

    def test_parse_base_url_supports_schemes_ports_paths_and_rejects_invalid(self):
        self.assertEqual(
            http_transport.parse_base_url('https://maas.qianwenaiapi.com/compatible-mode/v1'),
            ('https', 'maas.qianwenaiapi.com', None, '/compatible-mode/v1'),
        )
        self.assertEqual(
            http_transport.parse_base_url('https://api.deepseek.com/v1/'),
            ('https', 'api.deepseek.com', None, '/v1'),
        )
        self.assertEqual(
            http_transport.parse_base_url('http://127.0.0.1:8080/v1'),
            ('http', '127.0.0.1', 8080, '/v1'),
        )
        self.assertEqual(
            http_transport.parse_base_url('https://openrouter.ai/api/v1'),
            ('https', 'openrouter.ai', None, '/api/v1'),
        )
        for bad_url in (
            '',
            '   ',
            'ftp://example.com/v1',
            'https:///no-host',
            'https://example.com/v1?key=1',
            'https://example.com/v1#frag',
            'https://user:pass@example.com/v1',
            'https://example.com:badport/v1',
        ):
            with self.subTest(bad_url=bad_url), self.assertRaises(ValueError):
                http_transport.parse_base_url(bad_url)

    def test_local_http_base_url_uses_http_connection_and_custom_path(self):
        custom = adapter.OpenAICompatibleModelAdapter(
            'sk-local-key',
            model_version='local-vlm',
            base_url='http://127.0.0.1:8080/custom/v1',
            extra_headers={'HTTP-Referer': 'https://app.example.com'},
            extra_body={'temperature': 0.2},
            max_output_tokens=8192,
        )
        payload = json.loads(custom.summary_payload(ModelRequest(3600.0, (VisualEvidence(0.0, b'JPEG'),))))
        self.assertEqual(payload['model'], 'local-vlm')
        self.assertEqual(payload['temperature'], 0.2)
        self.assertEqual(payload['max_tokens'], 8192)
        self.assertNotIn('enable_thinking', payload)

        reply = {
            'id': 'local-1',
            'model': 'local-vlm',
            'choices': [{'finish_reason': 'stop', 'message': {'content': candidates()['zh']['markdown']}}],
            'usage': {'prompt_tokens': 10, 'completion_tokens': 20},
        }
        with patch.object(http_transport, 'json_request', return_value=reply) as req:
            response = custom.analyze(self.request, lambda: True, self.phase)
        self.assertEqual(response.model_version, 'local-vlm')
        args, kwargs = req.call_args
        self.assertEqual(args[0], '127.0.0.1')
        self.assertEqual(args[1], 'POST')
        self.assertEqual(args[2], '/custom/v1/chat/completions')
        self.assertEqual(args[3]['HTTP-Referer'], 'https://app.example.com')
        self.assertEqual(kwargs['scheme'], 'http')
        self.assertEqual(kwargs['port'], 8080)

    def test_text_only_adapter_omits_images_and_rejects_visual_only(self):
        text_only = adapter.OpenAICompatibleModelAdapter(
            'sk-text-key',
            model_version='text-only-llm',
            base_url='https://api.deepseek.com/v1',
            supports_vision=False,
        )
        payload = json.loads(text_only.summary_payload(self.request))
        content = payload['messages'][1]['content']
        self.assertTrue(all(item['type'] == 'text' for item in content))
        self.assertIn('No visual evidence was analyzed', content[0]['text'])
        with self.assertRaises(AdapterError) as raised:
            text_only.summary_payload(ModelRequest(30.0, (VisualEvidence(0.0, b'JPEG'),)))
        self.assertEqual(raised.exception.kind, 'input')

    def test_api_key_and_environment_overrides(self):
        for bad_key in ('', 'sk-sp-subscription-key', 'not-a-key', 'sk-bad key'):
            with self.subTest(bad_key=bad_key), self.assertRaises(ValueError):
                validate_dashscope_api_key(bad_key)
        for valid_key in ('sk-paygo-123', 'sk-ws-valid_key+1/='):
            with self.subTest(valid_key=valid_key):
                self.assertEqual(validate_dashscope_api_key(valid_key), valid_key)

        with patch.dict(
            os.environ,
            {
                'DASHSCOPE_API_KEY': KEY,
                'DASHSCOPE_BASE_URL': 'http://127.0.0.1:9000/v1',
                'QWEN_MODEL': 'qwen-custom-snapshot',
            },
            clear=True,
        ):
            self.assertEqual(model_selection.dashscope_base_url(), 'http://127.0.0.1:9000/v1')
            self.assertEqual(model_selection.qwen_model_id(), 'qwen-custom-snapshot')
            self.assertEqual(model_selection.available_models()[0], 'qwen-custom-snapshot')
            built = model_selection.build_adapter(MODEL)
            self.assertIsInstance(built, adapter.OpenAICompatibleModelAdapter)
            self.assertEqual(built.model_version, 'qwen-custom-snapshot')
            self.assertEqual(built._chat_path, '/v1/chat/completions')
            self.assertEqual(built._scheme, 'http')
            self.assertEqual(built._port, 9000)

        with patch.dict(os.environ, {'DASHSCOPE_BASE_URL': 'ftp://bad.example.com/v1'}, clear=True):
            with self.assertRaises(ValueError):
                model_selection.dashscope_base_url()

    def test_thinking_param_and_visual_facts_json_object(self):
        sheet = VisualEvidence(0.0, b'JPEG', sampled_seconds=(0, 6))
        facts_request = ModelRequest(12.0, (sheet,), transcript=(), visual_facts_only=True)
        payload = json.loads(self.adapter.summary_payload(facts_request))
        self.assertEqual(payload['model'], DEFAULT_CHAT_MODEL)
        self.assertNotIn('modalities', payload)
        self.assertIs(payload['enable_thinking'], False)
        self.assertNotIn('enable_search', payload)
        self.assertNotIn('vl_high_resolution_images', payload)
        self.assertEqual(payload['response_format'], {'type': 'json_object'})
        self.assertEqual(payload['max_tokens'], 4096)
        self.assertNotIn('reasoning_effort', payload)

        facts_doc = {'facts': [{'cell_id': 1, 'source': 'visual', 'text': 'Slide title shown'}]}
        with patch.object(http_transport, 'json_request', return_value={
            'id': 'qwen-facts-1',
            'model': MODEL,
            'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(facts_doc)}}],
            'usage': {'prompt_tokens': 120, 'completion_tokens': 30},
        }):
            response = self.adapter.analyze(facts_request, lambda: True, self.phase)
        self.assertEqual(response.visual_facts, ({'timestamp_seconds': 0, 'source': 'visual', 'text': 'Slide title shown'},))

    def test_no_llm_adapter_exposes_asr_methods(self):
        self.assertFalse(hasattr(self.adapter, 'upload_audio'))
        self.assertFalse(hasattr(self.adapter, 'transcribe'))

    def test_summary_waits_for_a_response_delayed_more_than_eight_seconds(self):
        request = ModelRequest(3, (VisualEvidence(0, b'JPEG'),))
        with DelayedChatGateway(8.25) as gateway, \
                patch.object(http_transport.http.client, 'HTTPSConnection', gateway.connection):
            result = self.adapter.analyze(request, lambda: None, self.phase)
        self.assertEqual(set(result.localized_candidates), {'zh'})
        self.assertEqual(gateway.requests, 1)
        self.assertEqual(self.phase.call_args_list[-1].args, ('FINISHED',))

    def test_summary_deadline_does_not_resend(self):
        request = ModelRequest(3, (VisualEvidence(0, b'JPEG'),), timeout_seconds=.2)
        with DelayedChatGateway(2) as gateway, \
                patch.object(http_transport.http.client, 'HTTPSConnection', gateway.connection):
            with self.assertRaises(AdapterError) as failure:
                self.adapter.analyze(request, lambda: None, self.phase)
        self.assertEqual(failure.exception.kind, 'timeout')
        self.assertEqual(gateway.requests, 1)
        self.phase.assert_called_once_with('SUMMARY_SUBMITTING')

    def test_long_summary_reads_markdown_sse_and_final_usage(self):
        request = ModelRequest(6953, (VisualEvidence(0, b'JPEG'),), transcript=(
            TranscriptSegment(0, 1, 'Fixture'),))
        with DelayedChatGateway(.01, stream_parts=summary_stream()) as gateway, patch.object(
                http_transport.http.client, 'HTTPSConnection', gateway.connection):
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
                http_transport.http.client, 'HTTPSConnection', gateway.connection):
            with self.assertRaises(AdapterError) as failure:
                self.adapter.analyze(request, lambda: None, self.phase)
        self.assertEqual((failure.exception.kind, failure.exception.request_id, failure.exception.usage.output_tokens),
                         ('output_truncated', 'stream-fixture', 9000))
        self.assertEqual(gateway.requests, 1)
        self.assertEqual(self.phase.call_args_list[-1].args, ('FINISHED',))

    def test_long_summary_deadline_still_applies_after_reasoning_event(self):
        request = ModelRequest(3600, (VisualEvidence(0, b'JPEG'),), timeout_seconds=.3)
        with DelayedChatGateway(2, stream_parts=summary_stream()) as gateway, patch.object(
                http_transport.http.client, 'HTTPSConnection', gateway.connection):
            with self.assertRaises(AdapterError) as failure:
                self.adapter.analyze(request, lambda: None, self.phase)
            self.assertTrue(gateway.sent_first_event.is_set())
        self.assertEqual(failure.exception.kind, 'timeout')
        self.assertEqual(gateway.requests, 1)
        self.phase.assert_called_once_with('SUMMARY_SUBMITTING')

    def test_incomplete_stream_preserves_usage(self):
        conn = Mock()
        conn.getresponse.return_value = StreamReply(b''.join(summary_stream(done=False)))
        conn.sock = Mock()
        with patch.object(http_transport.http.client, 'HTTPSConnection', return_value=conn):
            with self.assertRaises(AdapterError) as raised:
                self.adapter.analyze(self.request, lambda: True, self.phase)
        self.assertEqual(raised.exception.kind, 'unavailable')
        self.assertEqual(raised.exception.usage.input_tokens, 23000)

    def test_tool_calls_in_stream_are_rejected(self):
        event = b'data: ' + json.dumps({
            'id': 'qwen-tool',
            'choices': [{'index': 0, 'delta': {'tool_calls': [{'id': '1'}]}, 'finish_reason': None}],
        }).encode() + b'\n\n'
        conn = Mock()
        conn.getresponse.return_value = StreamReply(event + b'data: [DONE]\n\n')
        conn.sock = Mock()
        with patch.object(http_transport.http.client, 'HTTPSConnection', return_value=conn):
            with self.assertRaises(AdapterError) as raised:
                self.adapter.analyze(self.request, lambda: True, self.phase)
        self.assertEqual(raised.exception.kind, 'invalid_response')

    def test_provider_statuses_do_not_retry(self):
        for status, kind in ((401, 'auth'), (429, 'rate_limit'), (400, 'invalid_response'), (503, 'unavailable')):
            with self.subTest(status=status):
                self.phase.reset_mock()
                with patch.object(http_transport, 'json_request', side_effect=http_transport.ProviderStatus(status)) as req:
                    with self.assertRaises(AdapterError) as raised:
                        self.adapter.analyze(self.request, lambda: True, self.phase)
                self.assertEqual(raised.exception.kind, kind)
                req.assert_called_once()
                expected_phases = [('SUMMARY_SUBMITTING',), ('FINISHED',)] if 400 <= status < 500 and status != 408 else [('SUMMARY_SUBMITTING',)]
                self.assertEqual([entry.args for entry in self.phase.call_args_list], expected_phases)

    def test_rejects_open_video_and_invalid_duration(self):
        for req in (
            ModelRequest(3.0, (VisualEvidence(0.0, b'JPEG'),), open_video=lambda: io.BytesIO(b'123')),
            ModelRequest(0.0, (VisualEvidence(0.0, b'JPEG'),)),
        ):
            with self.subTest(req=req), self.assertRaises(AdapterError) as raised:
                self.adapter.analyze(req, lambda: True, self.phase)
            self.assertEqual(raised.exception.kind, 'input')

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
                with patch.object(http_transport, 'json_request', return_value=raw) as http, \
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
        with patch.object(http_transport, 'json_request', return_value=reply) as http:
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
            with self.subTest(seconds=seconds), patch.object(http_transport, 'json_request', return_value=raw) as http:
                self.adapter.analyze(ModelRequest(seconds, (VisualEvidence(0, b'JPEG'),)),
                                     lambda: None, self.phase)
                payload = json.loads(http.call_args.args[4])
                self.assertEqual(payload['max_tokens'], budget)
                self.assertIs(payload['stream'], True)
                self.assertEqual(payload['stream_options'], {'include_usage': True})

    def test_frame_budget_fails_before_network(self):
        frame = VisualEvidence(0, b'a' * (adapter.MAX_FRAME_BYTES + 1))
        with patch.object(http_transport, 'json_request') as transport:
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
        with patch.object(adapter.logger, 'warning') as log:
            filtered = adapter._validated_facts({'facts': [
                {'cell_id': 1, 'source': 'visual', 'text': 'slide shown'},
                {'timestamp_seconds': 50.0, 'source': 'speech', 'text': 'far outside cues'},
            ]}, request)
        self.assertEqual(filtered, ({'timestamp_seconds': 0.0, 'source': 'visual', 'text': 'slide shown'},))
        log.assert_called_once()
        no_speech = ModelRequest(120.0, (sheet,), transcript=(), visual_facts_only=True)
        with patch.object(adapter.logger, 'warning') as log:
            filtered_no_speech = adapter._validated_facts({'facts': [
                {'cell_id': 1, 'source': 'visual', 'text': 'slide shown'},
                {'timestamp_seconds': 12.0, 'source': 'speech', 'text': 'invented speech'},
            ]}, no_speech)
        self.assertEqual(filtered_no_speech, ({'timestamp_seconds': 0.0, 'source': 'visual', 'text': 'slide shown'},))
        log.assert_called_once()
        with self.assertRaisesRegex(ValueError, '^speech_timestamp$'):
            adapter._validated_facts({'facts': [
                {'timestamp_seconds': 50.0, 'source': 'speech', 'text': 'far outside cues'},
            ]}, request)

    def test_markdown_note_prompt_styles_and_compact_budget(self):
        from app.visual_summary import _compact, _fit_synthesis_request

        self.assertEqual(self.adapter.prompt_version, 'note-v5')
        self.assertTrue(self.adapter.supports_visual_facts)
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

    def test_large_summary_request_expands_write_timeout_past_eight_seconds(self):
        observed_timeouts = []

        class RecordingConnection(http_transport.http.client.HTTPConnection):
            def __init__(self, host, timeout):
                super().__init__(host, timeout=timeout)
                self._connect_timeout = timeout
                self.sock = Mock()
                self.sock.settimeout.side_effect = observed_timeouts.append

            def request(self, method, path, body=None, headers=None):
                self.sent_len = len(body)

        body = b'x' * (2 * 1024 * 1024)
        deadline = time.monotonic() + 300
        with patch.object(http_transport.http.client, 'HTTPSConnection', RecordingConnection), \
                patch.object(http_transport, '_summary_reply', return_value={'ok': True}):
            result = http_transport.json_request(
                DASHSCOPE_HOST, 'POST', CHAT_COMPLETIONS_PATH, {}, body, lambda: True, summary_deadline=deadline
            )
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
        with patch.object(http_transport, 'json_request', return_value=raw_missing_key):
            with self.assertRaises(AdapterError) as raised:
                self.adapter.analyze(request, lambda: True, self.phase)
        self.assertEqual(raised.exception.kind, 'invalid_response')
        self.assertEqual(raised.exception.diagnostic_reason, 'visual_facts_document (keys=items)')

    def test_visual_summary_resumes_cached_batches_and_annotates_failure_batch(self):
        from app.visual_summary import summarize_visual, visual_cache_key, plan_batches

        f1 = VisualEvidence(0, b'A' * 100, sampled_seconds=(0, 6))
        f2 = VisualEvidence(12, b'B' * 100, sampled_seconds=(12, 18))
        request = ModelRequest(30.0, (f1, f2), prompt_version='test-v1', timeout_seconds=300)
        fake_adapter = SimpleNamespace(
            model_version='deepseek-v4.1-flash',
            adapter_version='openai-compat-v1',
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
                    'deepseek-v4.1-flash', 'openai-compat-v1',
                    visual_facts=({'timestamp_seconds': 12, 'source': 'visual', 'text': 'Batch 2 fact'},),
                )
            return ModelResponse(
                {'language': 'zh', 'note_style': 'detailed', 'markdown': '# Summary\n\nBody'},
                (), 'req-syn', TokenUsage(20, 15, 0),
                'deepseek-v4.1-flash', 'openai-compat-v1',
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

    def test_mode_requires_both_switches_and_valid_key(self):
        with patch.dict(os.environ, {'WORKER_PROCESSOR_MODE': 'qwen', 'MODEL_CALLS_ENABLED': 'false'}, clear=True):
            with self.assertRaises(ValueError):
                _configured_processor()
            os.environ['MODEL_CALLS_ENABLED'] = 'true'
            with self.assertRaises(ValueError):
                _configured_processor()
            os.environ['DASHSCOPE_API_KEY'] = KEY
            with patch('app.pipeline.run_pipeline') as pipeline:
                context = SimpleNamespace(task={'requested_model': MODEL})
                _configured_processor()(context)
                self.assertIsInstance(pipeline.call_args.kwargs['adapter'], adapter.OpenAICompatibleModelAdapter)
                self.assertEqual(pipeline.call_args.kwargs['adapter'].model_version, MODEL)
        with patch.dict(os.environ, {'WORKER_PROCESSOR_MODE': 'offline', 'DASHSCOPE_API_KEY': KEY}, clear=True):
            with patch('app.pipeline.run_pipeline') as pipeline:
                _configured_processor()(SimpleNamespace(task={}))
                self.assertIsNone(pipeline.call_args.kwargs['adapter'])

    def test_model_registry_supports_dynamic_and_declarative_models(self):
        future_id = 'future-omni-v9'
        spec = model_selection.ModelSpec(
            id=future_id,
            display_name='Future Omni v9',
            enabled=lambda: True,
            base_url='http://127.0.0.1:9999/v1',
            api_key_env='FUTURE_API_KEY',
            max_output_tokens=16384,
        )
        try:
            model_selection.register_model(spec)
            with patch.dict(os.environ, {'FUTURE_API_KEY': 'sk-future-123'}, clear=True):
                self.assertIn(future_id, model_selection.available_models())
                self.assertEqual(model_selection.validate_choice(future_id), future_id)
                self.assertTrue(model_selection.is_model_enabled(future_id))
                built = model_selection.build_adapter(future_id)
                self.assertIsInstance(built, adapter.OpenAICompatibleModelAdapter)
                self.assertEqual(built.model_version, future_id)
                self.assertEqual(built.max_output_tokens, 16384)
                self.assertEqual(built._chat_path, '/v1/chat/completions')
                with self.assertRaises(InputError):
                    model_selection.validate_choice('unregistered-model')
        finally:
            model_selection.MODEL_REGISTRY.pop(future_id, None)


if __name__ == '__main__':
    unittest.main()
