import unittest

from docx import Document

from collect_corrections import docx_blocks, extract_candidates
from fixed_pdf import fit_text
from technical_text import acronym_case, expand_acronym_context, normalize_technical_terms
from translation import mask_long_identifiers, protected_fields, quality_issues


class ArchitectureTest(unittest.TestCase):
    def test_case_aware_glossary_keeps_russian_inflections(self):
        self.assertEqual(
            normalize_technical_terms("К транзакционным логам и с транзакционными логами."),
            "К журналам транзакций и с журналами транзакций.",
        )
        self.assertEqual(normalize_technical_terms("О предиктивной аналитике."), "О прогнозной аналитике.")
        self.assertEqual(normalize_technical_terms("Питание сотрудников."), "Питание сотрудников.")
        self.assertEqual(normalize_technical_terms("Управление электропитанием."), "Управление электрическим питанием.")

    def test_acronym_case_preserves_code_and_detects_a_mixed_script_typo(self):
        original = "PostgreSQL и VPN, стандарт ISO"
        output = acronym_case("PostgreSQL-қа, VPN-дан және ISO-дің")
        self.assertEqual(output, "PostgreSQL-ге, VPN-нен және ISO-ның")
        self.assertEqual(acronym_case("VPN желіде"), "VPN желісінде")
        self.assertEqual(protected_fields(original), protected_fields(output))
        self.assertNotEqual(protected_fields(original), protected_fields(output.replace("ISO", "ISО")))
        self.assertNotEqual(protected_fields("ISO-9001"), protected_fields("ISO 9001"))

    def test_acronym_context_preserves_the_case_trigger(self):
        self.assertEqual(expand_acronym_context("Подключитесь к PostgreSQL через VPN."),
                         "Подключитесь к системе PostgreSQL через сеть VPN.")
        self.assertEqual(expand_acronym_context("В VPN ограничьте доступ."), "В сети VPN ограничьте доступ.")
        self.assertEqual(expand_acronym_context("Письмо от ISO."), "Письмо от ISO.")
        self.assertTrue(quality_issues("В VPN ограничьте доступ.", "VPN жылы кіруді шектеңіз."))
        text, slots = mask_long_identifiers("К PostgreSQL через VPN, код ITEM-123A", keep_named=True)
        self.assertIn("PostgreSQL через VPN", text)
        self.assertEqual(list(slots.values()), ["ITEM-123A"])

    def test_cell_wrap_respects_font_floor_and_height(self):
        self.assertIsNone(fit_text("word word", "Helvetica", 10, 29, 1))
        size, _, lines = fit_text("word word", "Helvetica", 10, 29, 1, extra_height=12)
        self.assertEqual(size, 10)
        self.assertEqual(len(lines), 2)
        self.assertIsNone(fit_text("word word", "Helvetica", 10, 29, 1, extra_height=8))
        self.assertIsNone(fit_text("word", "Helvetica", 8, 14, 1))

    def test_docx_diff_collects_changed_table_cell_without_auto_approval(self):
        source, draft, final = Document(), Document(), Document()
        for document, heading, cell in (
            (source, "Общие сведения.", "Проверьте договор № 48."),
            (draft, "Жалпы мәліметтер.", "№ 48 шартты көріңіз."),
            (final, "Жалпы мәліметтер.", "№ 48 шартты тексеріңіз."),
        ):
            document.add_paragraph(heading)
            document.add_table(rows=1, cols=1).cell(0, 0).text = cell
        pairs, skipped = extract_candidates(*(docx_blocks(doc) for doc in (source, draft, final)))
        self.assertEqual(skipped, {})
        self.assertEqual(len(pairs), 1)
        self.assertIn("cell", pairs[0]["block"])
        self.assertEqual(pairs[0]["kk"], "№ 48 шартты тексеріңіз.")
        self.assertIs(pairs[0]["approved"], False)

    def test_docx_diff_rejects_mismatched_identifiers_and_structure(self):
        key = (0,)
        source = {key: "Проверьте договор № 48."}
        draft = {key: "№ 48 шартты көріңіз."}
        corrected = {key: "№ 49 шартты тексеріңіз."}
        self.assertEqual(extract_candidates(source, draft, corrected), ([], {"check_alignment_or_fields": 1}))
        with self.assertRaisesRegex(ValueError, "Block structure"):
            extract_candidates(source, draft, {(1,): corrected[key]})
