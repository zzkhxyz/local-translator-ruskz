import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

import translation
from app import health


class SingleEngine(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.model = Path(tmp.name) / "model-new"
        for name, value in [("translation.model_path", self.model), ("translation.engine_device", None)]:
            patcher = patch(name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        env = patch.dict(os.environ, TRANSLATOR_CT2_MODEL="", TRANSLATOR_ADAPTER="",
                         TRANSLATOR_BACKEND="", TRANSLATOR_DEVICE="")
        env.start()
        self.addCleanup(env.stop)

    def export(self, name):
        path = self.model.with_name(name)
        path.mkdir()
        (path / "model.bin").touch()

    def test_only_the_export_of_the_current_weights_is_used(self):
        self.export("model-ct2-int8")
        self.export("other-ct2")
        self.assertEqual(translation.engine_backend(), "pytorch")
        self.export("model-new-ct2")
        self.assertEqual(translation.engine_backend(), "ctranslate2")
        self.assertNotIn("modes", health())

    def test_broken_cuda_falls_back_to_cpu(self):
        gpu, cpu = MagicMock(), MagicMock()
        gpu.translate_batch.side_effect = RuntimeError("cublas64_12.dll is not found")
        with patch("ctranslate2.get_cuda_device_count", return_value=1), \
                patch("ctranslate2.Translator", side_effect=[gpu, cpu]):
            self.assertIs(translation.ct2_translator("path", 4), cpu)
        self.assertEqual(translation.engine_device, "cpu")

    def test_fast_engine_allows_repeated_words(self):
        engine = MagicMock()
        engine.translate_batch.return_value = []
        tokenizer = MagicMock()
        tokenizer.return_value.input_ids = [[1]]
        for retry in (False, True):
            translation.generate_candidates(None, tokenizer, engine, ["Текст"], retry=retry)
            self.assertFalse(engine.translate_batch.call_args.kwargs.get("no_repeat_ngram_size"))
