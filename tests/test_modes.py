import unittest
from unittest.mock import patch
from collections import OrderedDict
from pathlib import Path
from tempfile import TemporaryDirectory
from translation import load_engine, available_modes
from app import TranslationRequest, translate
from fastapi import HTTPException
import os


class Modes(unittest.TestCase):
    def test_selection_and_cache(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, TRANSLATOR_CACHE_SIZE="5",
                TRANSLATOR_CT2_MODEL="", TRANSLATOR_ADAPTER=""), patch("translation.model_path", Path(tmp)/"model"):
            self.assertNotIn("fast", available_modes())
            with self.assertRaises(HTTPException):
                translate(TranslationRequest(text="Текст", mode="fast"))
            for directory, file in [("model", "model.safetensors"), ("model-ct2-int8", "model.bin")]:
                path = Path(tmp)/directory
                path.mkdir()
                (path/file).touch()
            self.assertEqual(set(available_modes()), {"strict", "fast"})
            with patch("translation.phrase_cache", OrderedDict()), patch("translation.ready_engine",
                    return_value=(None, None, None)), patch("translation.split_long_paragraph",
                    side_effect=lambda s, t: [s]), patch("translation.generate_candidates",
                    side_effect=[["Есеп дайын."], ["Есеп әзір."]]) as gen:
                for mode, expected in [("fast","Есеп дайын."), ("strict","Есеп әзір."), ("fast","Есеп дайын.")]:
                    result = translate(TranslationRequest(text="Отчет готов.", mode=mode))
                    self.assertEqual(result["translation"], expected)
                    self.assertEqual(result["mode"], mode)
                self.assertEqual(gen.call_count, 2)

    def test_loading_strict_does_not_flush_fast_cache(self):
        cache = OrderedDict({("fast", "a"): "b", "old": "stale"})
        with TemporaryDirectory() as tmp, patch("translation.model_path", Path(tmp)), patch("translation.phrase_cache", cache):
            load_engine.cache_clear()
            with self.assertRaises(HTTPException):
                load_engine("strict")
            self.assertIn(("fast", "a"), cache)
