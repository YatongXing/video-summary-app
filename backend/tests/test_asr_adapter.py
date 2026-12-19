"""Unit tests for modular ASR adapter registry, Qwen3.8-Flash, and DeepSeek snapshot routing."""
import json
import os
import unittest
from unittest.mock import patch

from app import asr_adapter, model_selection
from app.deepseek_adapter import DeepSeekModelAdapter
from app.media import InputError
from app.model_adapter import AdapterError, ModelRequest, VisualEvidence
from app.qwen_adapter import QwenFlashModelAdapter, QwenModelAdapter

KEY = 'sk-test-1234567890'


class AsrAdapterAndModelRegistryTests(unittest.TestCase):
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

    def test_qwen_flash_and_deepseek_snapshot_adapters_and_alias_routing(self):
        req = ModelRequest(60.0, (VisualEvidence(0.0, b'JPEG'),))

        omni = QwenModelAdapter(KEY)
        omni_payload = json.loads(omni.summary_payload(req))
        self.assertEqual(omni.model_version, 'qwen3.8-omni-flash')

        flash = QwenFlashModelAdapter(KEY)
        flash_payload = json.loads(flash.summary_payload(req))
        self.assertEqual(flash.model_version, 'qwen3.8-flash')

        ds = DeepSeekModelAdapter(KEY)
        ds_payload = json.loads(ds.summary_payload(req))
        self.assertEqual(ds.model_version, 'deepseek-v4.1-flash-1214')

        for name, payload in (('omni', omni_payload), ('flash', flash_payload), ('deepseek', ds_payload)):
            with self.subTest(adapter=name):
                self.assertNotIn('modalities', payload)
                self.assertNotIn('vl_high_resolution_images', payload)
                self.assertNotIn('enable_search', payload)
                self.assertIs(payload['enable_thinking'], True)
        self.assertEqual(set(omni_payload), set(flash_payload))
        self.assertEqual(set(omni_payload), set(ds_payload))

        ds_custom = DeepSeekModelAdapter(KEY, model_version='deepseek-v4.1-flash-1017')
        self.assertEqual(ds_custom.model_version, 'deepseek-v4.1-flash-1017')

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
            self.assertEqual(model_selection.build_adapter('deepseek-v4.1-flash').model_version, 'deepseek-v4.1-flash-1017')
            self.assertEqual(model_selection.build_adapter('qwen3.8-flash').model_version, 'qwen3.8-flash')


if __name__ == '__main__':
    unittest.main()
