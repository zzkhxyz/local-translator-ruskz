from io import BytesIO
import unittest
from unittest.mock import patch

from docx import Document
import pdfplumber
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen.canvas import Canvas

from document_translation import pdf_columns, translate_document
from fixed_pdf import fit_text, source_blocks
from legal_forms import preserve_typography
from translation import (finish_translation, mask_long_identifiers, protected_fields, quality_issues,
                         restore_identifiers, split_sentences, translate_paragraphs)


class Tokenizer:
    def encode(self, text, **kwargs):
        return text.split()


class SecondStressTest(unittest.TestCase):
    def test_formula_is_hidden_and_restored_verbatim(self):
        formula = r"\(P = S \times 0,001 \times D\)"
        source = f"Рассчитайте пеню по формуле {formula}, включая $a.b$."
        masked, slots = mask_long_identifiers(source)
        self.assertNotIn(r"\times", masked)
        self.assertEqual(restore_identifiers(masked, slots), source)
        self.assertNotEqual(protected_fields(source), protected_fields(source.replace(r"\times", r"\tmes")))
        spaced = formula.replace(" = ", "   =   ")
        self.assertEqual(pdf_columns(spaced + "    504 000,00"), [spaced, "504 000,00"])
        prices = "Внесите $500, затем $250."
        self.assertEqual(mask_long_identifiers(prices), (prices, {}))
        self.assertEqual(preserve_typography("Объём / масса $x/y$.", "Көлем/салмақ $x/y$."),
                         "Көлем / салмақ $x/y$.")

    def test_table_code_and_unit_survive_as_independent_cells(self):
        document = Document()
        cells = document.add_table(rows=1, cols=4).rows[0].cells
        source = ["(исп. УХЛ4.2)", "шт.", "2", "504 000,00"]
        for cell, text in zip(cells, source, strict=True):
            cell.text = text
        buffer = BytesIO()
        document.save(buffer)
        with patch("translation.load_engine", return_value=(object(), Tokenizer(), None)), \
                patch("translation.generate_candidates", side_effect=AssertionError("Table fields must bypass the model")):
            result, *_ = translate_document(".docx", buffer.getvalue(), lambda *_: None)
        cells = Document(BytesIO(result)).tables[0].rows[0].cells
        self.assertEqual([cell.text for cell in cells], ["(исп. УХЛ4.2)", "дана", "2", "504 000,00"])
        text = "См. исп. УХЛ4.2. Далее проверка."
        self.assertTrue(split_sentences(text)[0].endswith("УХЛ4.2."))
        self.assertNotEqual(protected_fields("УХЛ4.2"), protected_fields("УХЛ4.3"))
        self.assertNotEqual(protected_fields(source[-1]), protected_fields("504 000,0"))

    def test_early_eos_does_not_make_an_unfinished_sentence_valid(self):
        source = "Начисляется 0,1 процента в день, но не более 10 процентов от суммы договора."
        result = "Шарт сомасының 0,1 пайызы және 10 пайызы мөлшерінде, бі"
        self.assertIn("пропущен конец предложения", quality_issues(source, result))
        reviews = {}
        with patch("translation.load_engine", return_value=(object(), Tokenizer(), None)), \
                patch("translation.generate_candidates", side_effect=lambda *args, retry: [result] * (3 if retry else 1)) as generate:
            self.assertEqual(translate_paragraphs([source], sentencewise=True, review=reviews), [source])
        self.assertTrue(generate.call_args_list[-1].kwargs["retry"])
        self.assertIn("модель не завершила перевод", reviews[0][1])

    def test_registered_name_and_signature_survive_while_labels_are_localized(self):
        source = ["ПОКУПАТЕЛЬ:", "ПОСТАВЩИК:", "АО «ПромСнаб-Караганда»",
                  "СМГС", "_________________ М.П.", "No р/с", "Сериялық No"]
        with patch("translation.load_engine", return_value=(object(), Tokenizer(), None)), \
                patch("translation.generate_candidates", side_effect=AssertionError("Fixed labels must bypass the model")):
            result = translate_paragraphs(source, sentencewise=True)
        self.assertEqual(result, ["САТЫП АЛУШЫ:", "ӨНІМ БЕРУШІ:", "«ПромСнаб-Караганда» АҚ",
                                  "СМГС", "_________________ М.О.", "Р/с №", "Сериялық №"])
        self.assertNotEqual(protected_fields("АО «ПромСнаб-Караганда»"),
                            protected_fields("«Өнеркәсіптік жабдықтау-Қарағанды» АҚ"))
        self.assertEqual(protected_fields("Договор No ЖЖ-2026/07"), protected_fields("Шарт № ЖЖ-2026/07"))
        marker, slots = mask_long_identifiers("No ЖЖ-2026/07")
        self.assertEqual(restore_identifiers("№ " + marker, slots), "No ЖЖ-2026/07")
        self.assertNotEqual(protected_fields("СМГС"), protected_fields("МАГС"))
        self.assertTrue(quality_issues("Груз перевозят по СМГС.", "Жүк СМГС-ден тасымалданады."))
        self.assertEqual(finish_translation("Груз перевозят по СМГС.", "Жүк СМГС келісімге сәйкес тасымалданады."),
                         "Жүк СМГС келісіміне сәйкес тасымалданады.")
        self.assertEqual(finish_translation("Груз перевозят по СМГС.", "Жүк СМГС келiсiмге сәйкес тасымалданады."),
                         "Жүк СМГС келісіміне сәйкес тасымалданады.")
        self.assertTrue(quality_issues("Сохраните копии логов.", "Лобтардың көшірмелерін сақтаңыз."))

    def test_pdf_grid_splits_touching_cells_and_amount_fits_as_one_token(self):
        data = BytesIO()
        canvas = Canvas(data, pagesize=(180, 100))
        canvas.setFont("Helvetica", 10)
        for y in (30, 55, 80):
            canvas.line(20, y, 150, y)
        for x in (20, 64, 150):
            canvas.line(x, 30, x, 80)
        canvas.drawString(48, 63, "X1")
        canvas.drawString(65, 63, "504 000,00")
        canvas.drawString(48, 38, "X2")
        canvas.drawString(65, 38, "504 000,00")
        canvas.save()
        with pdfplumber.open(BytesIO(data.getvalue()), laparams={}) as document:
            self.assertEqual([block.text for block in source_blocks(document.pages[0])],
                             ["X1", "504 000,00", "X2", "504 000,00"])
        width = pdfmetrics.stringWidth("504 000,00", "Helvetica", 8)
        fitted, _, rows = fit_text("504 000,00", "Helvetica", 10, width, 1)
        self.assertEqual(fitted, 8)
        self.assertEqual(rows[0][1][0][0], "504 000,00")
        self.assertIsNone(fit_text("504 000,00", "Helvetica", 10, width - 1, 1))
