from io import BytesIO
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from docx import Document
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader
from reportlab.pdfgen.canvas import Canvas

from app import app, job
import launch


def pdf_fixture():
    stream = BytesIO()
    canvas = Canvas(stream)
    canvas.drawString(72, 750, "Contract No 2026-17")
    canvas.showPage()
    canvas.drawString(72, 750, "Amount: 125000")
    canvas.save()
    return stream.getvalue()


class UnifiedApplication(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.pdf = pdf_fixture()

    def convert(self, target, files):
        return self.client.post("/pdf/v1/convert", data={"target": target}, files=files)

    def test_navigation_and_health(self):
        self.assertEqual(self.client.get("/health").status_code, 200)
        self.assertIn("/pdf/", self.client.get("/").text)
        self.assertEqual(self.client.get("/pdf/health").status_code, 200)
        self.assertEqual(self.client.get("/pdf/").status_code, 200)
        self.assertIn("/pdf/v1/convert", self.client.get("/pdf/").text)
        self.assertIn('href="/ui.css"', self.client.get("/").text)
        self.assertIn('href="/ui.css"', self.client.get("/pdf/").text)
        self.assertEqual(self.client.get("/ui.css").status_code, 200)

    def test_converter_shortcut_opens_same_service(self):
        with patch("sys.argv", ["launch.py", "--page", "pdf"]), \
                patch("launch.service_ready", return_value=True), \
                patch("launch.webbrowser.open") as browser:
            launch.main()
        browser.assert_called_once_with("http://127.0.0.1:8092/pdf/")

    def test_images_to_pdf(self):
        uploads = []
        for kind in ("PNG", "JPEG", "WEBP"):
            data = BytesIO()
            Image.new("RGB", (100, 80), "#123456").save(data, kind)
            uploads.append(("files", (f"page.{kind.lower()}", data.getvalue())))
        response = self.convert("pdf", uploads)
        self.assertEqual(response.status_code, 200, response.text[:300])
        self.assertEqual(len(PdfReader(BytesIO(response.content)).pages), 3)

    def test_pdf_outputs_and_compression(self):
        for kind in ("png", "jpg"):
            with self.subTest(target=kind):
                response = self.convert(kind, [("files", ("sample.pdf", self.pdf))])
                self.assertEqual(response.status_code, 200)
                with ZipFile(BytesIO(response.content)) as archive:
                    self.assertEqual(archive.namelist(), [f"page-001.{kind}", f"page-002.{kind}"])
                    for name in archive.namelist():
                        with Image.open(BytesIO(archive.read(name))) as image:
                            image.verify()
        response = self.convert("txt", [("files", ("sample.pdf", self.pdf))])
        self.assertEqual(response.status_code, 200)
        self.assertIn("Contract No 2026-17", response.text)
        response = self.convert("docx", [("files", ("sample.pdf", self.pdf))])
        self.assertEqual(response.status_code, 200)
        self.assertIn("Amount: 125000", "\n".join(p.text for p in Document(BytesIO(response.content)).paragraphs))
        response = self.client.post("/pdf/v1/compress", files={"file": ("sample.pdf", self.pdf)})
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(response.content), len(self.pdf))
        self.assertEqual([p.extract_text() for p in PdfReader(BytesIO(response.content)).pages],
                         [p.extract_text() for p in PdfReader(BytesIO(self.pdf)).pages])

    def test_failure_and_shared_busy_lock(self):
        self.assertEqual(self.convert("pdf", [("files", ("bad.png", b"invalid"))]).status_code, 422)
        self.assertEqual(self.convert("txt", [("files", ("bad.pdf", b"invalid"))]).status_code, 415)
        with job:
            response = self.convert("txt", [("files", ("sample.pdf", self.pdf))])
            self.assertEqual(response.status_code, 429)
        self.assertEqual(self.convert("txt", [("files", ("sample.pdf", self.pdf))]).status_code, 200)
