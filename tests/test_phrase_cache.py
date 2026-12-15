from collections import OrderedDict
import os
import unittest
from unittest.mock import patch

from translation import translate_paragraphs


class Tokenizer:
    def encode(self, text, **kwargs):
        return text.split()


class PhraseCacheTest(unittest.TestCase):
    def test_retranslates_only_changed_or_unverified_sentences(self):
        cache = OrderedDict()
        kept = "Проверьте журнал осмотров."
        changed = "Проверьте журнал инструктажей."
        incomplete = "Отправьте договор до пятницы."
        results = {
            kept: "Тексеру журналын тексеріңіз.",
            changed: "Нұсқама журналын тексеріңіз.",
            incomplete: "Шартты жұмаға дейін",
        }
        batches = []

        def generate(torch, tokenizer, model, sources, *, retry):
            batches.extend(sources)
            return [results[source] for source in sources for _ in range(3 if retry else 1)]

        with patch.dict(os.environ, {"TRANSLATOR_CACHE_SIZE": "2"}), \
                patch("translation.phrase_cache", cache), \
                patch("translation.load_engine", return_value=(object(), Tokenizer(), None)), \
                patch("translation.generate_candidates", side_effect=generate):
            first = translate_paragraphs([kept, incomplete], sentencewise=True)
            self.assertEqual(first, [results[kept], incomplete])
            self.assertEqual(list(cache), [kept])
            batches.clear()
            reviews = {}
            second = translate_paragraphs([kept, changed, incomplete], sentencewise=True, review=reviews)
        self.assertEqual(second, [results[kept], results[changed], incomplete])
        self.assertNotIn(kept, batches)
        self.assertIn(changed, batches)
        self.assertIn(incomplete, batches)
        self.assertEqual(list(cache), [kept, changed])
        self.assertIn(2, reviews)
