from io import BytesIO
import unittest
from unittest.mock import patch

from docx import Document

from document_translation import translate_document
from translation import mask_long_identifiers, quality_issues, restore_identifiers, split_sentences


class TranslationGuardsTest(unittest.TestCase):
    def test_sentence_boundaries_preserve_references(self):
        self.assertEqual(
            split_sentences("См. п. 8.2 договора от 12.03.2027 г. Ответ отправлен на audit@example.test. Срок не истёк."),
            ["См. п. 8.2 договора от 12.03.2027 г.", "Ответ отправлен на audit@example.test.", "Срок не истёк."],
        )
        self.assertEqual(split_sentences("Выпол\u00ad нены работы."), ["Выполнены работы."])

    def test_masked_fields_require_exact_order_and_count(self):
        source = "ИИН 191223004455, договор № 12/2026, код ID-49C, почта aa@example.test."
        masked, slots = mask_long_identifiers(source, all_fields=True)
        first, second, *_ = slots
        self.assertEqual(restore_identifiers(masked, slots), source)
        self.assertEqual(restore_identifiers(masked.replace(first, "999").replace(second, first).replace("999", second), slots), "")
        self.assertEqual(restore_identifiers(f"{masked} {first}", slots), "")
        self.assertEqual(restore_identifiers(masked.replace(second, ""), slots), "")

    def test_output_checks_keep_known_latin_names(self):
        self.assertNotIn("неожиданная латиница", quality_issues("Система Microsoft.", "Microsoft жүйесі."))
        self.assertIn("неожиданная латиница", quality_issues("Не отключайте систему.", "ЖүЙEні өшірмеңіз."))
        self.assertIn("повтор фразы", quality_issues("Оповестите сотрудника.",
                                                   "Мен мұны істеймін мен мұны істеймін мен мұны істеймін."))

    def test_docx_flags_unfinished_translation_when_source_is_kept(self):
        source = Document()
        source.add_paragraph("Уведомление требует проверки.")
        data = BytesIO()
        source.save(data)

        def unfinished(paragraphs, progress, *, sentencewise, review):
            review[0] = (False, ["модель не завершила перевод"])
            return paragraphs

        with patch("document_translation.translate_paragraphs", side_effect=unfinished):
            result, numeric, skipped, warnings = translate_document(".docx", data.getvalue(), lambda *_: None)
        doc = Document(BytesIO(result))
        self.assertEqual((numeric, skipped, warnings), ([], 0, [1]))
        self.assertEqual(doc.paragraphs[0].text, source.paragraphs[0].text)
        self.assertIn("модель не завершила", doc.comments.get(0).text)
