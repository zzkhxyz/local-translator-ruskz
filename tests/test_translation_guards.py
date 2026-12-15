from io import BytesIO
import unittest
from unittest.mock import patch

from docx import Document

from document_translation import translate_document
from legal_forms import preserve_typography
from translation import mask_long_identifiers, quality_issues, restore_identifiers, split_sentences
from technical_text import expand_technical_shorthand, fixed_technical_label, split_numbered_line
from translation import completed_sequence, normalize_kazakh, protected_fields


class TranslationGuardsTest(unittest.TestCase):
    def test_technical_abbreviations_do_not_split_sentences(self):
        self.assertEqual(
            split_sentences("Свяжитесь по телефону, доб. 1042, исп. Иванов, ст. 4. Ответьте в срок."),
            ["Свяжитесь по телефону, доб. 1042, исп. Иванов, ст. 4.", "Ответьте в срок."],
        )

    def test_technical_field_integrity_includes_operators_and_scripts(self):
        for original, corrupted in (("2× Intel", "2 Intel"), ("2×1400 Вт", "21400 Вт"),
                                    ("t ≤ 300 мс", "t 300 мс"), ("ISO 27001", "ISО 27001"),
                                    ("Тұмар-CSP", "Тұмар-СSP")):
            with self.subTest(original=original):
                self.assertNotEqual(protected_fields(original), protected_fields(corrupted))

    def test_domain_errors_are_flagged(self):
        self.assertTrue(quality_issues("Контролируйте электропитание.", "Тамақтануды тексеріңіз."))
        self.assertTrue(quality_issues("Сохраните транзакционные логи.", "Лобтарды сақтаңыз."))
        self.assertTrue(quality_issues("Включите криптографическую защиту.", "Өлшемдік қорғанысты қосыңыз."))

    def test_output_near_token_limit_is_not_complete(self):
        self.assertTrue(completed_sequence([0, 4, 5, 1, 0, 0], 1, 10))
        self.assertFalse(completed_sequence([0, 4, 5, 6], 1, 10))
        self.assertFalse(completed_sequence([0, 4, 5, 6, 7, 8, 9, 10, 1], 1, 10))

    def test_list_prefix_keeps_punctuation_and_spacing(self):
        self.assertEqual(split_numbered_line("1.2\tОписание"), ("1.2\t", "Описание"))
        self.assertEqual(split_numbered_line("2  Проверка"), ("2  ", "Проверка"))
        self.assertEqual(split_numbered_line("2× Intel"), ("", "2× Intel"))
        self.assertEqual(split_numbered_line("55 мс"), ("", "55 мс"))
        self.assertEqual(split_numbered_line("15.12.2026 срок"), ("", "15.12.2026 срок"))

    def test_expansion_requires_context_for_ambiguous_abbreviations(self):
        self.assertEqual(expand_technical_shorthand("12 лиц. на ПО"), "12 лицензий на ПО")
        self.assertEqual(expand_technical_shorthand("12 лиц. старше 18 лет"), "12 лиц. старше 18 лет")
        self.assertEqual(expand_technical_shorthand("БП 2×1400 Вт и ОЗУ"), "блок питания 2×1400 Вт и оперативная память")
        self.assertEqual(normalize_kazakh("No 09-12/2026"), "№ 09-12/2026")

    def test_phone_and_email_remain_distinct_fields(self):
        source = "Свяжитесь по телефону +7 (727) 123-45-67, доб. 831, e-mail: help@example.test."
        result = fixed_technical_label(source)
        self.assertIn("қос. 831 нөміріне хабарласыңыз, e-mail: help@example.test.", result)
        self.assertEqual(protected_fields(source), protected_fields(result))

    def test_license_unit_needs_context_from_its_table_row(self):
        self.assertEqual(fixed_technical_label("4 лиц.", row_context="Лицензия на ПО 4 лиц."), "4 лицензия")
        self.assertEqual(fixed_technical_label("4 лиц.", row_context="Участники 4 лиц."), "4 лиц.")
        self.assertTrue(quality_issues("4 лиц.", "4 лиц."))

    def test_defined_roles_use_the_contract_formula(self):
        source = "АО «Форте» (далее — Заказчик), ИП (далее — Исполнитель), договор (далее — Договор)."
        draft = "«Форте» АҚ (бұдан әрі — Тапсырыс беруші), ЖК (бұқабында - Орындаушы), шарт (әрі қарай — Шарт)."
        self.assertEqual(preserve_typography(source, draft),
                         "«Форте» АҚ (бұдан әрі — Тапсырыс беруші), ЖК (бұдан әрі — Орындаушы), шарт (бұдан әрі — Шарт).")

    def test_docx_preserves_ambiguous_unit_and_uses_explicit_table_context(self):
        source = Document()
        table = source.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "Лицензии на ПО"
        table.cell(0, 1).text = "4 лиц."
        table.cell(1, 0).text = "Участники"
        table.cell(1, 1).text = "6 лиц."
        data = BytesIO()
        source.save(data)
        with patch("document_translation.translate_paragraphs", side_effect=lambda paragraphs, *a, **k: paragraphs):
            result, _, _, warnings = translate_document(".docx", data.getvalue(), lambda *_: None)
        doc = Document(BytesIO(result))
        self.assertEqual(doc.tables[0].cell(0, 1).text, "4 лицензия")
        self.assertEqual(doc.tables[0].cell(1, 1).text, "6 лиц.")
        self.assertEqual(warnings, [4])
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
