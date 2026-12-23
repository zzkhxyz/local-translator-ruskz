"""Все операции конвертера и веб-обезличивание: проверяется содержимое результата."""
import io
import unittest
from urllib.parse import unquote
from zipfile import ZipFile

from docx import Document
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader
from reportlab.pdfgen.canvas import Canvas

import anonymizer_service
import app

client = TestClient(app.app)


def make_pdf(*labels):
    result = io.BytesIO()
    canvas = Canvas(result)
    for label in labels:
        canvas.drawString(100, 700, label)
        canvas.showPage()
    canvas.save()
    return result.getvalue()


def texts(data, password=None):
    reader = PdfReader(io.BytesIO(data))
    if password:
        reader.decrypt(password)
    return [page.extract_text() for page in reader.pages]


def labels(data):
    return [text.split()[0] for text in texts(data)]


class PageOperations(unittest.TestCase):
    def call(self, operation, *files, **fields):
        uploads = [("files", (f"{i}.pdf", data, "application/pdf")) for i, data in enumerate(files)]
        return client.post("/pdf/v1/pages", files=uploads, data={"operation": operation, **fields})

    def ok(self, *args, **kwargs):
        response = self.call(*args, **kwargs)
        self.assertEqual(response.status_code, 200, response.text)
        return response.content

    def setUp(self):
        self.pdf = make_pdf("p1", "p2", "p3")

    def test_merge(self):
        self.assertEqual(labels(self.ok("merge", self.pdf, make_pdf("x1"))), ["p1", "p2", "p3", "x1"])

    def test_split(self):
        with ZipFile(io.BytesIO(self.ok("split", self.pdf))) as archive:
            self.assertEqual(len(archive.namelist()), 3)
        with ZipFile(io.BytesIO(self.ok("split", self.pdf, pages="1-2, 3"))) as archive:
            self.assertEqual([labels(archive.read(n)) for n in archive.namelist()], [["p1", "p2"], ["p3"]])

    def test_extract_delete_reorder(self):
        self.assertEqual(labels(self.ok("extract", self.pdf, pages="3,1")), ["p3", "p1"])
        self.assertEqual(labels(self.ok("delete", self.pdf, pages="2")), ["p1", "p3"])
        self.assertEqual(labels(self.ok("reorder", self.pdf, pages="3,1-2")), ["p3", "p1", "p2"])

    def test_rotate(self):
        pages = PdfReader(io.BytesIO(self.ok("rotate", self.pdf, pages="2", angle=180))).pages
        self.assertEqual([page.rotation for page in pages], [0, 180, 0])

    def test_watermark_and_numbers(self):
        self.assertTrue(all("Құпия копия" in t for t in texts(self.ok("watermark", self.pdf, text="Құпия копия"))))
        self.assertIn("2 / 3", texts(self.ok("numbers", self.pdf))[1])
        rotated = self.ok("rotate", self.pdf, angle=90)
        self.assertIn("1 / 3", texts(self.ok("numbers", rotated))[0])

    def test_protect_and_unlock(self):
        locked = self.ok("protect", self.pdf, password="secret12")
        self.assertTrue(PdfReader(io.BytesIO(locked)).is_encrypted)
        self.assertEqual(self.call("unlock", locked, password="wrong").status_code, 422)
        self.assertEqual(self.call("rotate", locked).status_code, 422)
        opened = self.ok("unlock", locked, password="secret12")
        self.assertFalse(PdfReader(io.BytesIO(opened)).is_encrypted)
        self.assertEqual(labels(opened), ["p1", "p2", "p3"])

    def test_errors_are_readable(self):
        for operation, fields in [("extract", {"pages": "9"}), ("extract", {"pages": "a-b"}), ("delete", {"pages": "1-3"}),
                                  ("reorder", {"pages": "1,2"}), ("merge", {}), ("watermark", {}), ("unlock", {"password": "x"})]:
            with self.subTest(operation=operation, **fields):
                response = self.call(operation, self.pdf, **fields)
                self.assertEqual(response.status_code, 422, response.text)
                self.assertTrue(response.json()["detail"])
        self.assertEqual(self.call("merge", self.pdf, b"not a pdf").status_code, 415)


class Conversions(unittest.TestCase):
    def convert(self, name, data, target):
        response = client.post("/pdf/v1/convert", files=[("files", (name, data))], data={"target": target})
        self.assertEqual(response.status_code, 200, response.text)
        return response.content

    def test_existing_conversions(self):
        picture = io.BytesIO()
        Image.new("RGB", (40, 40), "green").save(picture, "PNG")
        self.assertEqual(len(texts(self.convert("a.png", picture.getvalue(), "pdf"))), 1)
        pdf = make_pdf("hello", "world")
        self.assertIn(b"hello", self.convert("a.pdf", pdf, "txt"))
        docx = self.convert("a.pdf", pdf, "docx")
        self.assertIn("world", "\n".join(p.text for p in Document(io.BytesIO(docx)).paragraphs))
        for target in ("png", "jpg"):
            with ZipFile(io.BytesIO(self.convert("a.pdf", pdf, target))) as archive:
                self.assertEqual(len(archive.namelist()), 2)
        response = client.post("/pdf/v1/compress", files={"file": ("a.pdf", pdf)})
        self.assertEqual((response.status_code, labels(response.content)), (200, ["hello", "world"]))
        if client.get("/pdf/health").json()["office_available"]:
            self.assertIn("world", "".join(texts(self.convert("a.docx", docx, "pdf"))))


@unittest.skipUnless(anonymizer_service.python_path(), "окружение anonymizer не установлено")
class Anonymization(unittest.TestCase):
    source = "Директор Иванов И.И., ИИН 900101300123, тел. +7 701 000 11 22"

    def mask(self, password="password123", **data):
        return client.post("/anonymize/v1/mask", files={"file": ("a.txt", self.source.encode())},
                           data={"password": password, **data})

    def unmask(self, masked, vault, password="password123", **data):
        return client.post("/anonymize/v1/unmask", files={"file": ("m.txt", masked), "vault": ("a.vault", vault)},
                           data={"password": password, **data})

    def test_round_trip(self):
        response = self.mask()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn("IIN=1", unquote(response.headers["x-notes"]))
        with ZipFile(io.BytesIO(response.content)) as archive:
            masked, vault = archive.read("document.masked.txt"), archive.read("document.vault")
        self.assertNotIn("900101300123", masked.decode())
        self.assertNotIn(b"900101300123", vault)
        self.assertEqual(self.unmask(masked, vault).content.decode(), self.source)
        wrong = self.unmask(masked, vault, password="other-password")
        self.assertEqual((wrong.status_code, wrong.json()["detail"]), (422, "Неверный пароль или повреждённый vault."))

    def test_docx_and_dictionary(self):
        document = Document()
        document.add_paragraph("Объект Ковчег, ИИН 900101300123")
        data = io.BytesIO()
        document.save(data)
        response = client.post("/anonymize/v1/mask", files={"file": ("a.docx", data.getvalue())},
                               data={"password": "password123", "terms": "Ковчег"})
        self.assertEqual(response.status_code, 200, response.text)
        with ZipFile(io.BytesIO(response.content)) as archive:
            masked = Document(io.BytesIO(archive.read("document.masked.docx"))).paragraphs[0].text
        self.assertEqual(masked, "Объект [[CUSTOM_1]], ИИН [[IIN_1]]")

    def test_guards(self):
        self.assertEqual(self.mask(password="short").status_code, 422)
        foreign = client.post("/anonymize/v1/mask", files={"file": ("a.txt", b"x")}, data={"password": "password123"},
                              headers={"origin": "http://evil.example"})
        self.assertEqual(foreign.status_code, 403)
        bad = client.post("/anonymize/v1/mask", files={"file": ("a.pdf", b"x")}, data={"password": "password123"})
        self.assertEqual(bad.status_code, 415)

    def test_pages(self):
        for url in ("/", "/pdf/", "/anonymize/"):
            self.assertIn('href="/anonymize/"', client.get(url).text)


if __name__ == "__main__":
    unittest.main()


class RemovedPagesDoNotSurvive(unittest.TestCase):
    def test_linked_page_is_really_removed(self):
        from pypdf import PdfWriter
        from pypdf.annotations import Link

        import page_tools

        writer = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf("keep", "SECRET"))))
        writer.add_annotation(0, Link(rect=(0, 0, 50, 50), target_page_index=1))
        buffer = io.BytesIO()
        writer.write(buffer)

        def streams(data):
            reader = PdfReader(io.BytesIO(data))
            found = b""
            for number in range(1, reader.trailer["/Size"]):
                item = reader.get_object(number)
                if hasattr(item, "get_data"):
                    found += item.get_data()
            return found

        for operation, pages in [("delete", "2"), ("extract", "1"), ("split", "1")]:
            with self.subTest(operation):
                data, kind = page_tools.run(operation, [buffer.getvalue()], pages=pages)
                if kind == "zip":
                    data = ZipFile(io.BytesIO(data)).read("part-001.pdf")
                self.assertIn(b"keep", streams(data))
                self.assertNotIn(b"SECRET", streams(data))
