from io import BytesIO
import unittest

from docx import Document

from document_translation import translate_document
from legal_forms import fixed_legal_label
from translation import finish_translation, protected_fields, quality_issues


class BureaucraticTranslationTest(unittest.TestCase):
    def test_supplier_remains_the_same_party_in_heading_and_clauses(self):
        self.assertEqual(finish_translation(
            "Поставщик выплачивает неустойку; уведомление направляется Поставщику.",
            "Жеткізуші тұрақсыздық айыбын төлейді; хабарлама Жеткізушіге жіберіледі.",
        ), "Өнім беруші тұрақсыздық айыбын төлейді; хабарлама Өнім берушіге жіберіледі.")
        self.assertEqual(finish_translation("Курьер доставки уведомлён.", "Жеткізушіге хабарланды."),
                         "Жеткізушіге хабарланды.")

    def test_archival_reference_keeps_case_and_identifier(self):
        source = "Подлинник хранится в деле № КО-2027/19."
        result = finish_translation(source, "Түпнұсқа № КО-2027/19 істе сақталады.")
        self.assertEqual(result, "Түпнұсқа № КО-2027/19 ісінде сақталады.")
        self.assertEqual(protected_fields(source), protected_fields(result))
        self.assertEqual(finish_translation("Заявителю направляется ответ.", "Жауап арыз берушіге жіберіледі."),
                         "Жауап өтініш берушіге жіберіледі.")

    def test_reversed_legal_effect_or_swapped_percentages_are_flagged(self):
        self.assertIn("не приостанавливает исполнение", quality_issues(
            "Подача жалобы не приостанавливает исполнение решения.",
            "Шағым беру шешімнің орындалуын тоқтата тұрады."))
        self.assertIn("не более 7 %", quality_issues(
            "Размер пени составляет 0,08 %, но не более 7 %.",
            "Өсімпұл 7 % құрайды және 0,08 %-ынан аспайды."))
        self.assertFalse(quality_issues("Размер пени составляет 0,08 %, но не более 7 %.",
                                      "Өсімпұл 0,08 % құрайды және 7 %-ынан аспайды."))

    def test_labels_for_financial_settlement_and_copy_counts(self):
        self.assertEqual(fixed_legal_label("ДОГОВОР О ПРИЁМКЕ И РАСЧЁТАХ"),
                         "ҚАБЫЛДАУ ЖӘНЕ ЕСЕП АЙЫРЫСУ ТУРАЛЫ ШАРТ")
        self.assertEqual(fixed_legal_label("В 2 экз."), "2 данада")
        self.assertEqual(fixed_legal_label("п. 7.2"), "7.2-тармақ")

    def test_word_table_value_uses_the_same_label_as_pdf(self):
        document = Document()
        document.add_table(rows=1, cols=1).cell(0, 0).text = "Значение"
        data = BytesIO()
        document.save(data)
        result, *_ = translate_document(".docx", data.getvalue(), lambda *_: None)
        self.assertEqual(Document(BytesIO(result)).tables[0].cell(0, 0).text, "Мәні")
