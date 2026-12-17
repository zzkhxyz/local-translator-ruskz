"""Offline API benchmark. Run with TRANSLATOR_MODEL set to the local PyTorch directory."""
from io import BytesIO
import json
import os
import re
from time import monotonic, sleep, perf_counter

from docx import Document
from docx.shared import RGBColor, Pt
from fastapi.testclient import TestClient

from app import app
from translation import phrase_cache, ready_engine, translation_mode, protected_fields

# Synthetic probes, never drawn from attached documents. Tests are deliberately
# independent of the production glossary and legal checks.
CASES = [
    ("Не подписывайте акт до завершения проверки.", r"қол\s+қойма"),
    ("Оплата производится в течение 5 рабочих дней.", r"5\s+жұмыс\s+күн"),
    ("Заявление зарегистрировано 12.03.2026.", r"тіркел"),
    ("Исполнитель обязан предоставить отчет.", r"міндетті(?!\s+емес)"),
    ("Передача данных запрещена.", r"тыйым\s+салын(?:ады|ған)"),
    ("Заказчик вправе расторгнуть договор.", r"құқылы(?!\s+емес)"),
    ("Поставщик не обязан оплачивать доставку.", r"міндетті\s+емес"),
    ("Сумма договора составляет 125 000 тенге.", r"теңге"),
    ("Срок действия договора продлен на 3 месяца.", r"ұзарт"),
    ("Персональные данные не подлежат разглашению.", r"жария\s+етілме"),
    ("Не отправляйте документы без согласования.", r"жіберме"),
    ("Проверьте журнал осмотров.", r"тексеріңіз"),
]


def request(client, mode):
    response = client.post("/v1/translate", json={"mode": mode, "text": "\n".join(s for s, _ in CASES)})
    response.raise_for_status()
    return response.json()


def check_document(client, mode):
    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "Заказчик"
    doc.sections[0].footer.paragraphs[0].text = "Исполнитель"
    cell = doc.add_table(1, 1).cell(0, 0)
    p = cell.paragraphs[0]
    p.paragraph_format.left_indent = Pt(18)
    label = p.add_run("Поставщик")
    label.bold = True
    label.font.color.rgb = RGBColor.from_string("CC3300")
    p.add_run("\tНе отправляйте документы без согласования.")
    buf = BytesIO()
    doc.save(buf)
    response = client.post("/v1/documents", data={"mode": mode}, files={"file": ("test.docx", buf.getvalue())})
    response.raise_for_status()
    url = "/v1/documents/" + response.json()["id"]
    deadline = monotonic() + 120
    while monotonic() < deadline:
        status = client.get(url).json()
        if status["status"] != "running":
            break
        sleep(.05)
    if status["status"] != "done" or status["mode"] != mode:
        raise RuntimeError(status)
    restored = Document(BytesIO(client.get(url + "/download").content))
    p = restored.tables[0].cell(0, 0).paragraphs[0]
    return all((p.text.startswith("Өнім беруші\t"), "жіберме" in p.text, p.runs[0].bold,
                str(p.runs[0].font.color.rgb) == "CC3300", p.paragraph_format.left_indent == Pt(18),
                restored.sections[0].header.paragraphs[0].text == "Тапсырыс беруші",
                restored.sections[0].footer.paragraphs[0].text == "Орындаушы",
                not status["skipped"], not status["numeric_warnings"], not status["terminology_warnings"]))


def main():
    for key, value in (("THREADS", "4"), ("BATCH_SIZE", "8"), ("CACHE_SIZE", "2048")):
        os.environ.setdefault("TRANSLATOR_" + key, value)
    passed = True
    with TestClient(app) as client:
        modes = client.get("/health").json()["modes"]
        if not modes:
            raise RuntimeError("No local model")
        for mode in modes:
            start = perf_counter()
            with translation_mode(mode):
                ready_engine()
            load = perf_counter() - start
            phrase_cache.clear()
            first = request(client, mode)
            second = request(client, mode)
            failed = [i for i, ((source, pattern), output) in enumerate(zip(
                CASES, first["translation"].splitlines(), strict=True), 1)
                if not re.search(pattern, output, re.I) or protected_fields(source) != protected_fields(output)]
            docx = check_document(client, mode)
            stable = first["translation"] == second["translation"]
            passed &= docx and stable and not failed and not first["review_lines"]
            print(json.dumps(dict(mode=mode, load_s=round(load, 2), first_ms=first["elapsed_ms"],
                                  repeat_ms=second["elapsed_ms"], total=len(CASES), failed=failed,
                                  review=first["review_lines"], docx=docx, stable=stable)), flush=True)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
