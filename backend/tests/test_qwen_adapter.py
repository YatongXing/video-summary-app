"""No-network contract tests for Qwen aligned with the DeepSeek evidence/ASR flow."""
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app import deepseek_adapter
from app.model_adapter import AdapterError, ModelRequest, TranscriptSegment, VisualEvidence
from app.qwen_adapter import BASE_URL, HOST, MODEL, PATH, QwenModelAdapter
from app.worker import _configured_processor
from test_deepseek_adapter import (
    AUDIO_BYTES,
    JOB,
    KEY,
    MockDeepSeekTransport,
    StreamReply,
    summary_stream,
)


class MockQwenTransport(MockDeepSeekTransport):
    expected_model = MODEL

    def request(self, method, path, body, headers):
        if method == 'POST' and path == PATH:
            assert self.host == HOST
            assert headers['Authorization'] == 'Bearer ' + KEY
            assert headers['Accept'] == 'text/event-stream'
            assert 'X-DashScope-OssResourceResolve' not in headers
            data = json.loads(body)
            assert data['model'] == self.expected_model
            assert data['modalities'] == ['text']
            assert data['enable_search'] is False
            assert data['stream'] is True and data['stream_options'] == {'include_usage': True}
            assert 'reasoning_effort' not in data
            if data.get('response_format'):
                assert data['enable_thinking'] is False
                assert data['response_format'] == {'type': 'json_object'}
            else:
                assert data['enable_thinking'] is True
            if any(part.get('type') == 'image_url' for part in data['messages'][1]['content']):
                assert data['vl_high_resolution_images'] is True
            else:
                assert 'vl_high_resolution_images' not in data
            self.reply = type(self)._stream_reply()
            return
        super().request(method, path, body, headers)

    @classmethod
    def _stream_reply(cls):
        return StreamReply(b''.join(summary_stream()))


class QwenTests(unittest.TestCase):
    def setUp(self):
        self.adapter = QwenModelAdapter(KEY)
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.audio_path = Path(workspace.name) / 'sample.m4a'
        self.audio_path.write_bytes(AUDIO_BYTES)
        self.audio = SimpleNamespace(start_seconds=0.0, end_seconds=3.0)
        self.phase = Mock()
        self.request = ModelRequest(3.0, (VisualEvidence(0.0, b'JPEG'),),
                                    transcript=(TranscriptSegment(0.1, 0.5, 'Synthetic cue'),))
        MockQwenTransport.submissions = 0
        MockQwenTransport.uploaded = None
        MockDeepSeekTransport.submissions = 0
        MockDeepSeekTransport.uploaded = None
        MockDeepSeekTransport.integration = False

    def test_api_key_and_environment_validation(self):
        for bad_key in ('', 'sk-sp-subscription-key', 'not-a-key', 'sk-bad key'):
            with self.subTest(bad_key=bad_key), self.assertRaises(ValueError):
                QwenModelAdapter(bad_key)
        for valid_key in ('sk-paygo-123', 'sk-ws-valid_key+1/='):
            with self.subTest(valid_key=valid_key):
                self.assertEqual(QwenModelAdapter(valid_key).model_version, MODEL)
        with patch.dict(os.environ, {'DASHSCOPE_API_KEY': KEY, 'DASHSCOPE_BASE_URL': BASE_URL, 'QWEN_MODEL': MODEL}, clear=True):
            self.assertEqual(QwenModelAdapter.from_environment().model_version, MODEL)
        with patch.dict(os.environ, {'DASHSCOPE_API_KEY': KEY, 'QWEN_MODEL': 'other-model'}, clear=True):
            with self.assertRaises(ValueError):
                QwenModelAdapter.from_environment()

    def test_audio_asr_and_markdown_note_with_thinking_enabled(self):
        with patch.object(deepseek_adapter.http.client, 'HTTPSConnection', MockQwenTransport):
            url = self.adapter.upload_audio(self.audio_path, lambda: True)
            segments = self.adapter.transcribe(url, self.audio, 3.0, lambda: True, self.phase)
            result = self.adapter.analyze(
                ModelRequest(3.0, (VisualEvidence(0.0, b'JPEG'),), transcript=segments),
                lambda: True,
                self.phase,
            )
        self.assertEqual(url, MockQwenTransport.uploaded)
        self.assertEqual(segments, (TranscriptSegment(0.1, 0.5, 'Synthetic transcript'),))
        self.assertEqual(set(result.localized_candidates), {'zh'})
        self.assertEqual(result.candidate['note_style'], 'detailed')
        self.assertIn('# 蓝色画面分析笔记', result.candidate['markdown'])
        self.assertEqual(result.usage.input_tokens, 23000)
        self.assertEqual(result.usage.output_tokens, 9000)
        self.assertEqual([entry.args for entry in self.phase.call_args_list], [
            ('ASR_SUBMITTING',), ('ASR_WAITING', JOB), ('ASR_COMPLETE',), ('SUMMARY_SUBMITTING',), ('FINISHED',),
        ])

    def test_visual_facts_disables_thinking_and_enables_json_object(self):
        sheet = VisualEvidence(0.0, b'JPEG', sampled_seconds=(0, 6))
        facts_request = ModelRequest(12.0, (sheet,), transcript=(), visual_facts_only=True)
        payload = json.loads(self.adapter.summary_payload(facts_request))
        self.assertEqual(payload['model'], MODEL)
        self.assertEqual(payload['modalities'], ['text'])
        self.assertIs(payload['enable_thinking'], False)
        self.assertIs(payload['enable_search'], False)
        self.assertIs(payload['vl_high_resolution_images'], True)
        self.assertEqual(payload['response_format'], {'type': 'json_object'})
        self.assertEqual(payload['max_tokens'], 4096)
        self.assertNotIn('reasoning_effort', payload)

        facts_doc = {'facts': [{'cell_id': 1, 'source': 'visual', 'text': 'Slide title shown'}]}
        with patch.object(deepseek_adapter, '_json_request', return_value={
            'id': 'qwen-facts-1',
            'model': MODEL,
            'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(facts_doc)}}],
            'usage': {'prompt_tokens': 120, 'completion_tokens': 30},
        }):
            response = self.adapter.analyze(facts_request, lambda: True, self.phase)
        self.assertEqual(response.visual_facts, ({'timestamp_seconds': 0, 'source': 'visual', 'text': 'Slide title shown'},))

    def test_visual_only_appends_no_speech_notice(self):
        request = ModelRequest(15.0, (VisualEvidence(0.0, b'JPEG'),))
        with patch.object(deepseek_adapter, '_json_request', return_value={
            'id': 'qwen-visual-only',
            'model': MODEL,
            'choices': [{'finish_reason': 'stop', 'message': {'content': '# 笔记\n\n## 1. 观察\n\n- 画面内容'}}],
            'usage': {'prompt_tokens': 50, 'completion_tokens': 20},
        }):
            response = self.adapter.analyze(request, lambda: True, self.phase)
        self.assertIn(deepseek_adapter.NO_SPEECH_NOTE['zh'], response.candidate['markdown'])

    def test_finish_length_is_classified_as_output_truncated(self):
        class TruncatedTransport(MockQwenTransport):
            @classmethod
            def _stream_reply(cls):
                return StreamReply(b''.join(summary_stream(finish='length')))

        with patch.object(deepseek_adapter.http.client, 'HTTPSConnection', TruncatedTransport):
            with self.assertRaises(AdapterError) as raised:
                self.adapter.analyze(self.request, lambda: True, self.phase)
        self.assertEqual(raised.exception.kind, 'output_truncated')
        self.assertEqual(raised.exception.request_id, 'stream-fixture')
        self.assertEqual(raised.exception.usage.output_tokens, 9000)

    def test_incomplete_stream_preserves_usage(self):
        class IncompleteTransport(MockQwenTransport):
            @classmethod
            def _stream_reply(cls):
                parts = summary_stream(done=False)
                return StreamReply(b''.join(parts))

        with patch.object(deepseek_adapter.http.client, 'HTTPSConnection', IncompleteTransport):
            with self.assertRaises(AdapterError) as raised:
                self.adapter.analyze(self.request, lambda: True, self.phase)
        self.assertEqual(raised.exception.kind, 'unavailable')
        self.assertEqual(raised.exception.usage.input_tokens, 23000)

    def test_tool_calls_in_stream_are_rejected(self):
        event = b'data: ' + json.dumps({
            'id': 'qwen-tool',
            'choices': [{'index': 0, 'delta': {'tool_calls': [{'id': '1'}]}, 'finish_reason': None}],
        }).encode() + b'\n\n'
        with patch.object(deepseek_adapter.http.client, 'HTTPSConnection') as conn:
            instance = conn.return_value
            instance.getresponse.return_value = StreamReply(event + b'data: [DONE]\n\n')
            with self.assertRaises(AdapterError) as raised:
                self.adapter.analyze(self.request, lambda: True, self.phase)
        self.assertEqual(raised.exception.kind, 'invalid_response')

    def test_provider_statuses_do_not_retry(self):
        for status, kind in ((401, 'auth'), (429, 'rate_limit'), (400, 'invalid_response'), (503, 'unavailable')):
            with self.subTest(status=status):
                with patch.object(deepseek_adapter, '_json_request', side_effect=deepseek_adapter.ProviderStatus(status)) as req:
                    with self.assertRaises(AdapterError) as raised:
                        self.adapter.analyze(self.request, lambda: True, self.phase)
                self.assertEqual(raised.exception.kind, kind)
                req.assert_called_once()

    def test_rejects_open_video_and_invalid_duration(self):
        for req in (
            ModelRequest(3.0, (VisualEvidence(0.0, b'JPEG'),), open_video=lambda: io.BytesIO(b'123')),
            ModelRequest(0.0, (VisualEvidence(0.0, b'JPEG'),)),
        ):
            with self.subTest(req=req), self.assertRaises(AdapterError) as raised:
                self.adapter.analyze(req, lambda: True, self.phase)
            self.assertEqual(raised.exception.kind, 'input')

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
                self.assertIsInstance(pipeline.call_args.kwargs['adapter'], QwenModelAdapter)
        with patch.dict(os.environ, {'WORKER_PROCESSOR_MODE': 'offline', 'DASHSCOPE_API_KEY': KEY}, clear=True):
            with patch('app.pipeline.run_pipeline') as pipeline:
                _configured_processor()(SimpleNamespace(task={}))
                self.assertIsNone(pipeline.call_args.kwargs['adapter'])

    def test_markdown_note_prompts_preferences_and_tiered_max_tokens(self):
        qwen = QwenModelAdapter(KEY)
        self.assertEqual(qwen.prompt_version, 'qwen-note-v5')
        self.assertTrue(qwen.supports_visual_facts)
        for seconds, expected_tokens in ((300.0, 32768), (1200.0, 49152), (4000.0, 65536)):
            payload = json.loads(
                qwen.summary_payload(
                    ModelRequest(seconds, (VisualEvidence(0.0, b'JPEG'),), language='zh', note_style='tutorial', extra_prompt='保留英文术语')
                )
            )
            self.assertEqual(payload['max_tokens'], expected_tokens)
            self.assertNotIn('response_format', payload)
            self.assertIs(payload['enable_thinking'], True)
            self.assertIs(payload['vl_high_resolution_images'], True)
            self.assertNotIn('reasoning_effort', payload)
            prompt = payload['messages'][0]['content']
            self.assertIn('教程步骤', prompt)
            self.assertIn('步骤速查总结', prompt)
            self.assertIn('额外信息', prompt)
            self.assertIn('<user_preferences>', prompt)
            self.assertIn('保留英文术语', prompt)


if __name__ == '__main__':
    unittest.main()
