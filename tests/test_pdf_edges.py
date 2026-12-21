import unittest
from io import BytesIO
import pdfplumber
from reportlab.pdfgen.canvas import Canvas
from fixed_pdf import source_blocks


class PDFEdges(unittest.TestCase):
    def test_curve_edges_and_straight_table_borders(self):
        buf = BytesIO()
        c = Canvas(buf, pagesize=(400, 500))
        path = c.beginPath()
        path.moveTo(100, 420)
        path.lineTo(100, 480)
        path.lineTo(240, 480)
        c.drawPath(path)
        c.drawString(35, 450, "Item")
        c.drawString(135, 450, "Value")
        c.save()
        with pdfplumber.open(BytesIO(buf.getvalue()), laparams={}) as pdf:
            page = pdf.pages[0]
            self.assertTrue(page.vertical_edges)
            self.assertEqual([block.text for block in source_blocks(page)], ["Item", "Value"])

    def test_nested_text_with_offset_preserves_position(self):
        from pypdf import PdfReader, PdfWriter
        from fixed_pdf import translate_fixed_pdf
        buf = BytesIO()
        c = Canvas(buf, pagesize=(400, 500))
        c.beginForm("header")
        c.drawString(50, 410, "2026")
        c.endForm()
        c.doForm("header")
        c.save()
        w = PdfWriter(clone_from=PdfReader(BytesIO(buf.getvalue())))
        w.pages[0].mediabox.lower_left = (0, 8)
        w.pages[0].mediabox.upper_right = (400, 508)
        temp = BytesIO()
        w.write(temp)
        output, *_ = translate_fixed_pdf(temp.getvalue(), lambda *_: None)
        with pdfplumber.open(BytesIO(output)) as pdf:
            self.assertEqual(pdf.pages[0].extract_text().strip(), "2026")
            self.assertAlmostEqual(pdf.pages[0].chars[0]["matrix"][5], 402, places=1)

    def test_narrow_fallback_is_bounded(self):
        from fixed_pdf import fit_block
        fit, scale = fit_block("2026", "Helvetica", 7, 14, 1, (0,), [], original=True)
        self.assertIsNotNone(fit)
        self.assertLess(scale, 1)
        self.assertLessEqual(fit[2][0][0] * scale, 14.01)
        self.assertIsNone(fit_block("2026", "Helvetica", 7, 3, 1, (0,), [], original=True)[0])

    def test_allow_small_horizontal_adjustment_before_leaving_russian(self):
        from fixed_pdf import fit_block
        fitted, scale = fit_block("2026", "Helvetica", 7, 14, 1, (0,), [])
        self.assertTrue(fitted)
        self.assertTrue(.86 <= scale < 1)
        self.assertIsNone(fit_block("2026", "Helvetica", 7, 12.5, 1, (0,), [])[0])
