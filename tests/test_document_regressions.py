from collections import OrderedDict
from io import BytesIO
import os
import unittest
from unittest.mock import patch

from docx import Document
from docx.shared import RGBColor, Pt
from docx_styles import replace_paragraph_text
from legal_forms import STYLE_WORDS
from translation import quality_issues, translate_paragraphs


class DocumentRegressionTest(unittest.TestCase):
    def test_split_highlight_round_trip(self):
        doc = Document()
        p = doc.add_paragraph()
        p.paragraph_format.first_line_indent = Pt(24)
        for part in ("Заказ", "чик"):
            run = p.add_run(part)
            run.bold = True
            run.font.color.rgb = RGBColor.from_string("AA2211")
        p.add_run(" проверил документы.")
        target = "Тапсырыс беруші құжаттарды тексерді."
        self.assertFalse(replace_paragraph_text(p, target, STYLE_WORDS))
        buf = BytesIO()
        doc.save(buf)
        buf.seek(0)
        restored = Document(buf).paragraphs[0]
        self.assertEqual(restored.text, target)
        self.assertEqual(restored.paragraph_format.first_line_indent, Pt(24))
        marked = [run for run in restored.runs if run.text and run.bold]
        self.assertEqual([r.text for r in marked], ["Тапсырыс беруші"])
        self.assertEqual(str(marked[0].font.color.rgb), "AA2211")

    def test_generation_loops(self):
        for phrase in ("құжат", "құжат қажет", "өтінішті бүгін беріңіз", "ол бүгін өтініш берді"):
            self.assertIn("повтор фразы", quality_issues("Подайте заявление.", ", ".join([phrase]*3) + "."))
        for text in ("2020 2020 2020", "Құжат қажет. Құжат берілді.", "Иә, иә."):
            self.assertNotIn("повтор фразы", quality_issues("Текст.", text))
        self.assertNotIn("повтор фразы", quality_issues("Да, да, да.", "Иә, иә, иә."))

    def test_loop_retried_before_caching(self):
        source = "Проверьте журнал осмотров."
        good = "Тексеру журналын тексеріңіз."
        cache = OrderedDict()
        with patch.dict(os.environ, {"TRANSLATOR_CACHE_SIZE": "2"}), \
                patch("translation.approved_translations", return_value={}), \
                patch("translation.phrase_cache", cache), \
                patch("translation.ready_engine", return_value=(None, None, None)), \
                patch("translation.split_long_paragraph", return_value=[source]), \
                patch("translation.generate_candidates", side_effect=[["Журнал қажет журнал қажет журнал қажет."], [good]*3]):
            self.assertEqual(translate_paragraphs([source], sentencewise=True), [good])
            self.assertEqual(cache[source], good)
