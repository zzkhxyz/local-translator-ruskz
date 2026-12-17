from io import BytesIO
import unittest
from unittest.mock import patch

from docx import Document
from docx.enum.text import WD_BREAK
from docx.shared import Pt
from translation import quality_issues, finish_translation
from document_translation import translate_document


class Fidelity(unittest.TestCase):
    def test_obligation_and_permission(self):
        for source, good, bad in [
            ("Оплата запрещена.", "Төлеуге тыйым салынады.", "Төлеуге рұқсат етіледі."),
            ("Не подписывайте акт.", "Актіге қол қоймаңыз.", "Актіге қол қойыңыз."),
            ("Он не обязан платить.", "Ол төлеуге міндетті емес.", "Ол төлеуге міндетті."),
            ("Заказчик вправе отказаться.", "Тапсырыс беруші бас тартуға құқылы.", "Тапсырыс беруші бас тартуға құқылы емес."),
            ("Не отправляйте отчет.", "Есепті жібермеңіз.", "Есепті жіберіңіз."),
            ("Данные не подлежат разглашению.", "Деректер жария етілмеуге тиіс.", "Деректер жария етілуге тиіс."),
        ]:
            with self.subTest(source=source):
                self.assertFalse(quality_issues(source, good))
                self.assertTrue(quality_issues(source, bad))

    def test_terminology(self):
        self.assertEqual(finish_translation("Передайте накладную.", "Жөнелтпе құжатты беріңіз."), "Жүкқұжатты беріңіз.")
        self.assertEqual(finish_translation("Накладные расходы", "Жөнелтпе құжат"), "Жөнелтпе құжат")
        self.assertEqual(finish_translation("Заказчик оплатил.", "Тапсырысшы төледі."), "Тапсырыс беруші төледі.")
        self.assertTrue(quality_issues("Передайте накладную.", "Құжатты беріңіз."))

    def test_contract_phrasing(self):
        for source, raw, expected in [
            ("Изменять состав работ", "Жұмыс құрамын ауыстыруға", "Жұмыс құрамын өзгертуге"),
            ("Нельзя менять состав работ без согласия.", "Жұмыс құрамын келісімсіз ауыстыруға болмайды.", "Жұмыс құрамын келісімсіз өзгертуге болмайды."),
            ("Заменить оборудование", "Жабдықты ауыстыруға", "Жабдықты ауыстыруға"),
            ("Отправьте письмо на mail@example.test", "Хатты mail@example.test жолдаңыз",
             "Хатты mail@example.test жіберіңіз"),
            ("Направьте сотрудника", "Қызметкерді жолдаңыз", "Қызметкерді жолдаңыз"),
            ("Не более 7 процентов стоимости", "Құннан 7 пайыздан аспайтын", "Құнның 7 пайызынан аспайтын"),
            ("Значение не более 7 процентов", "7 пайыздан аспайды", "7 пайыздан аспайды"),
        ]:
            with self.subTest(source=source):
                self.assertEqual(finish_translation(source, raw), expected)

    def test_inverted_prohibition(self):
        self.assertTrue(quality_issues("Передача данных запрещена.", "Деректерді беруге тыйым салынбайды."))

    def test_tab_list(self):
        doc = Document()
        doc.add_paragraph("Просим Исполнителя до 31.12.2026:")
        doc.add_paragraph("1.\tПодтвердить отсутствие материальных претензий к Заказчику.")
        buf = BytesIO()
        doc.save(buf)
        with patch("document_translation.translate_paragraphs", side_effect=lambda xs,*a,**kw: xs):
            output, *_ = translate_document(".docx",buf.getvalue(), lambda *_: None)
        text = Document(BytesIO(output)).paragraphs[1].text
        self.assertEqual(text, "1.\tТапсырыс берушіге материалдық талабы жоқ екенін растауды.")

    def test_word_layout(self):
        doc = Document()
        p = doc.add_table(1, 1).cell(0, 0).paragraphs[0]
        p.paragraph_format.left_indent = Pt(12)
        p.add_run("Заказчик").bold = True
        p.add_run("\tИсполнитель").italic = True
        p.add_run().add_break(WD_BREAK.PAGE)
        p.add_run("Поставщик")
        doc.sections[0].header.paragraphs[0].text = "  Заказчик\nИсполнитель  "
        doc.sections[0].footer.paragraphs[0].text = "Заказчик\tИсполнитель"
        buf = BytesIO()
        doc.save(buf)
        with patch("document_translation.translate_paragraphs",side_effect=lambda xs,*a,**kw: xs):
            data, warnings, skipped, issues = translate_document(".docx",buf.getvalue(), lambda *_: None)
        restored = Document(BytesIO(data))
        p = restored.tables[0].cell(0, 0).paragraphs[0]
        self.assertEqual(p.text, "Тапсырыс беруші\tОрындаушыӨнім беруші")
        self.assertEqual(len(p._p.xpath('.//w:br[@w:type="page"]')), 1)
        self.assertEqual(p.paragraph_format.left_indent, Pt(12))
        self.assertTrue(next(r for r in p.runs if "Орындаушы" in r.text).italic)
        self.assertTrue(next(r for r in p.runs if "беруші" in r.text).bold)
        self.assertEqual(restored.sections[0].header.paragraphs[0].text,"  Тапсырыс беруші\nОрындаушы  ")
        self.assertEqual(restored.sections[0].footer.paragraphs[0].text,"Тапсырыс беруші\tОрындаушы")
        self.assertEqual((warnings, skipped, issues), ([], 0, []))
