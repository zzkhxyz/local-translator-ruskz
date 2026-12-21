import unittest

from translation import finish_translation, quality_issues, protected_fields


class AdministrativeTerms(unittest.TestCase):
    def test_solidary_liability_keeps_specific_legal_meaning(self):
        source = "Стороны несут ответственность солидарно."
        raw = "Тараптар ортақ жауапкершілікте болады."
        expected = "Тараптар ортақтасқан жауапкершілікте болады."
        self.assertEqual(finish_translation(source, raw), expected)
        self.assertTrue(quality_issues(source, "Тараптар жауапкершілікте болады."))
        self.assertFalse(quality_issues(source, expected))
        self.assertEqual(finish_translation("Стороны несут общую ответственность.", raw), raw)

    def test_procedural_document_terminology(self):
        source = "Исполнительный документ утрачивает силу."
        target = "Атқару құжаты күшін жояды."
        self.assertEqual(finish_translation(source, target), "Атқарушылық құжаты күшін жояды.")
        self.assertTrue(quality_issues(source, "Құжат күшін жояды."))

    def test_petition_and_application_keep_separate_roles(self):
        source = "Комиссия обязана рассмотреть ходатайство по существу даже в случае отзыва основного заявления."
        raw = "Комиссия негізгі мәлімдемені қайтарып алған жағдайда да өтінішті мәні бойынша қарауға міндетті."
        expected = "Комиссия негізгі өтінішті қайтарып алған жағдайда да өтінішхатты мәні бойынша қарауға міндетті."
        self.assertEqual(finish_translation(source, raw), expected)
        self.assertTrue(quality_issues(source, raw))
        self.assertFalse(quality_issues(source, expected))

    def test_currency_case(self):
        source = "Сумма не превышает 500 000 тенге."
        target = "Сома 500 000 теңгедан аспайды."
        expected = "Сома 500 000 теңгеден аспайды."
        self.assertEqual(finish_translation(source, target), expected)
        self.assertEqual(protected_fields(source), protected_fields(expected))

    def test_monetary_range_detects_swapped_bounds(self):
        source = "Сумма расходов превышает 125 000 тенге, но не превышает 500 000 тенге."
        correct = "Шығыстар сомасы 125 000 теңгеден асқан, бірақ 500 000 теңгеден аспаған."
        swapped = "Шығыстар сомасы 500 000 теңгеден асқан, бірақ 125 000 теңгеден аспаған."
        self.assertEqual(protected_fields(source), protected_fields(swapped))
        self.assertFalse(quality_issues(source, correct))
        self.assertTrue(quality_issues(source, swapped))
        raw = "Шығыстар сомасы 125 000 теңгеден асады, бірақ 500 000 теңгеге аспайды."
        self.assertEqual(finish_translation(source, raw),
                         "Шығыстар сомасы 125 000 теңгеден асады, бірақ 500 000 теңгеден аспайды.")
        self.assertFalse(quality_issues(
            "Сумма не превышает 125 000 тенге, но не превышает 500 000 тенге.",
            "Сома 125 000 теңгеден аспайды, бірақ 500 000 теңгеден аспайды.",
        ))
