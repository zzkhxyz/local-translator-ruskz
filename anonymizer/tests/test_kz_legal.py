"""Типовые договоры и уведомления (RU / KZ). Все реквизиты вымышленные."""
import socket
import zipfile

import docx
import pytest
from docx.opc.constants import RELATIONSHIP_TYPE

from src import engine
from src.cli import main

RU_CONTRACT = """ДОГОВОР АРЕНДЫ № АР-15/2026
г. Алматы
ТОО «Ромашка Плюс», БИН 180240012345, в лице директора Ахметова Нурлана Серікұлы,
и гражданин Петров Пётр Петрович, ИИН 900515300123, удостоверение личности № 045123456,
дата рождения: 15.05.1990, заключили договор.
Адрес: г. Алматы, ул. Абая, д. 10, кв. 5
Объект: Казахстан, г. Астана, пр. Республики, 24, офис 301
ИИК KZ86 125K ZT50 0410 0100, БИК KCJBKZKX
Тел.: +7 (701) 123-45-67, e-mail: petrov@example.kz
Директор ______ Ахметов Н.С.
Арендатор ______ П.П. Петров
"""
RU_SECRETS = [
    "АР-15/2026", "Ромашка Плюс", "180240012345", "Ахметова Нурлана", "Петров Пётр Петрович",
    "900515300123", "045123456", "15.05.1990", "Абая", "Республики, 24", "KZ86 125K ZT50 0410 0100",
    "KCJBKZKX", "123-45-67", "petrov@example.kz", "Ахметов Н.С.", "П.П. Петров",
]

KZ_NOTICE = """ХАБАРЛАМА
«Алтын Дала» ЖШС, БСН 050140001234
Кімге: Серікбаев Арман Қайратұлы, ЖСН 850101400456
Мекенжайы: Астана қ., Мәңгілік Ел даңғылы, 8 үй, 12 пәтер
№ 77-К шарт бойынша қарызыңызды өтеуіңізді сұраймыз.
Телефон: 8 7172 55-44-33
"""
KZ_SECRETS = [
    "Алтын Дала", "050140001234", "Серікбаев Арман Қайратұлы", "850101400456",
    "Мәңгілік Ел", "12 пәтер", "77-К", "55-44-33",
]

RU_NOTICE = """УВЕДОМЛЕНИЕ по договору № 45 от 01.02.2026
ООО «Вектор», ИНН 7701234567, КПП 770101001, ОГРН 1027700123456,
р/с 40702810900000001234, БИК 044525225. Адрес: 125009, г. Москва, ул. Тверская, д. 7
Паспорт 4510 123456, СНИЛС 112-233-445 95, ИП Сидорова А.В.
"""
RU_NOTICE_SECRETS = [
    "Вектор", "7701234567", "770101001", "1027700123456", "40702810900000001234",
    "044525225", "Тверская", "4510 123456", "112-233-445 95", "Сидорова",
]


HARD_CASES = [
    ("ИВАНОВ ИВАН ИВАНОВИЧ", "ИВАНОВ"),
    ("Предприниматель Ким Виталий, действующий на основании талона", "Ким Виталий"),
    ("Получатель: Нурланова Айгерим", "Нурланова"),
    ("Я, Оспанов Ерлан, настоящим подтверждаю", "Оспанов"),
    ("Бір тараптан Әбенов Дәурен", "Әбенов"),
    ("проживает по адресу Алматы, Абая 150, квартира 3", "Абая 150"),
    ("Қарағанды қаласы, Бұқар жырау даңғылы 49", "жырау"),
    ("WhatsApp 7 701 123 45 67", "123 45 67"),
    ("свидетельство о регистрации № 12345-1910-ТОО", "12345-1910"),
    ("Дело № 7599-25-00-2/1234", "7599-25"),
    ("рожденный 3 марта 1985 г.", "3 марта 1985"),
]


@pytest.mark.parametrize("text, secret", HARD_CASES)
def test_hard_cases(text, secret):
    masked, mapping = engine.Anonymizer().anonymize(text)
    assert secret not in masked
    assert engine.deanonymize(masked, mapping) == text


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("попытка выйти в сеть")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.mark.parametrize(
    "text, secrets",
    [(RU_CONTRACT, RU_SECRETS), (KZ_NOTICE, KZ_SECRETS), (RU_NOTICE, RU_NOTICE_SECRETS)],
    ids=["ru-contract", "kz-notice", "ru-notice"],
)
def test_masks_everything_and_restores(text, secrets):
    masked, mapping = engine.Anonymizer().anonymize(text)
    assert [s for s in secrets if s in masked] == []
    assert engine.deanonymize(masked, mapping) == text


def test_does_not_mask_ordinary_legal_text():
    text = (
        "Договор заключён в г. Алматы. Арендодатель передаёт, а Арендатор принимает имущество. "
        "Согласно статье 272 Гражданского кодекса Республики Казахстан, пункт 3.1, "
        "оплата вносится до 05.01.2027, ставка 12 %. Права Сторон см. Приложение А."
    )
    assert engine.Anonymizer().anonymize(text) == (text, {})


def test_same_value_same_marker_and_adjacent_values_stay_separate():
    masked, mapping = engine.Anonymizer().anonymize("ИИН 900515300123 900515300123 900515300124")
    assert masked == "ИИН [[IIN_1]] [[IIN_1]] [[IIN_2]]"
    assert len(mapping) == 2


def test_value_without_context_is_masked_too():
    masked, _ = engine.Anonymizer().anonymize("Паспорт № 045123456.\nПовторно: 045123456. Сидоров А.А. и Сидоров.")
    assert "045123456" not in masked and "Сидоров" not in masked


def test_dictionary_and_preexisting_markers():
    text = "Проект «Ковчег», см. [[PERSON_1]] и Иванов И.И."
    masked, mapping = engine.Anonymizer(["ковчег"]).anonymize(text)
    assert "Ковчег" not in masked and "Иванов" not in masked
    assert engine.deanonymize(masked, mapping) == text


def test_restores_markers_mangled_by_llm():
    mapping = {"[[ID_DOC_1]]": "045123456"}
    for variant in ("[[ID_DOC_1]]", r"\[\[ID\_DOC\_1\]\]", "[ID_DOC_1]", "[[ ID_DOC_1 ]]"):
        assert engine.deanonymize(variant, mapping) == "045123456"


def test_vault_is_encrypted(tmp_path):
    path = tmp_path / "a.vault"
    engine.save_vault(path, {"[[PERSON_1]]": "Иванов"}, "secret")
    assert "Иванов".encode() not in path.read_bytes()
    assert engine.load_vault(path, "secret") == {"[[PERSON_1]]": "Иванов"}
    with pytest.raises(engine.VaultError):
        engine.load_vault(path, "wrong")


def _make_docx(path):
    document = docx.Document()
    document.core_properties.author = "Жанна Секретова"
    paragraph = document.add_paragraph("Директор: ")
    paragraph.add_run("Ахме").bold = True  # ФИО разорвано на несколько runs
    paragraph.add_run("тов Н.").italic = True
    paragraph.add_run("С.")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "ИИН"
    table.cell(0, 1).text = "900515300123"
    nested = table.cell(0, 1).add_table(rows=1, cols=1)
    nested.cell(0, 0).text = "БИН 180240012345"
    section = document.sections[0]
    section.header.paragraphs[0].text = "ТОО «Ромашка»"
    section.footer.paragraphs[0].text = "тел. +7 701 123 45 67"
    link = document.add_paragraph("Почта: petrov@example.kz")
    link.part.relate_to("mailto:petrov@example.kz", RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    document.save(path)


def _all_xml(path):
    with zipfile.ZipFile(path) as zf:
        return "".join(zf.read(n).decode("utf-8", "ignore") for n in zf.namelist())


def _visible(path):
    document = docx.Document(path)
    section = document.sections[0]
    table = document.tables[0]
    parts = [p.text for p in document.paragraphs + section.header.paragraphs + section.footer.paragraphs]
    parts += [table.cell(0, 1).paragraphs[0].text, table.cell(0, 1).tables[0].cell(0, 0).text]
    return parts


def test_docx_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGAL_ANON_PASSWORD", "secret")
    source = tmp_path / "contract.docx"
    _make_docx(source)

    assert main(["mask", str(source)]) == 0
    masked = tmp_path / "contract.masked.docx"
    xml = _all_xml(masked)
    for secret in ["Ахме", "900515300123", "180240012345", "Ромашка", "123 45 67", "petrov@", "Секретова"]:
        assert secret not in xml, secret
    runs = docx.Document(masked).paragraphs[0].runs
    assert runs[1].bold and runs[1].text.startswith("[[PERSON_")

    assert main(["unmask", str(masked), "--vault", str(tmp_path / "contract.vault")]) == 0
    assert _visible(tmp_path / "contract.restored.docx") == _visible(source)


def test_cli_txt_and_overwrite_protection(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGAL_ANON_PASSWORD", "secret")
    source = tmp_path / "notice.txt"
    source.write_bytes(KZ_NOTICE.replace("\n", "\r\n").encode("utf-8"))
    assert main(["mask", str(source)]) == 0
    vault_before = (tmp_path / "notice.vault").read_bytes()
    assert main(["mask", str(source)]) == 1  # vault не перезаписывается
    assert (tmp_path / "notice.vault").read_bytes() == vault_before
    assert main(["unmask", str(tmp_path / "notice.masked.txt"), "--vault", str(tmp_path / "notice.vault")]) == 0
    assert (tmp_path / "notice.restored.txt").read_bytes() == source.read_bytes()


def _make_reviewed_docx(path):
    document = docx.Document()
    paragraph = document.add_paragraph("Связь: почта, телефон.")
    for target in ("mailto:petrov@example.kz", "tel:+77011234567"):
        paragraph.part.relate_to(target, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    document.add_comment(paragraph.runs, "проверить", author="Айгуль Тестова", initials="АТ")
    document.add_comment(paragraph.runs, "ок", author="Борис Примеров", initials="БП")
    document.save(path)


def _meta(path):
    document = docx.Document(path)
    authors = [(c.author, c.initials) for c in document.comments]
    links = sorted(r.target_ref for r in document.part.rels.values() if r.is_external)
    return authors, links


@pytest.mark.parametrize("restore", [False, True])
def test_reviewers_and_contact_links(tmp_path, monkeypatch, capsys, restore):
    monkeypatch.setenv("LEGAL_ANON_PASSWORD", "secret")
    source = tmp_path / "a.docx"
    _make_reviewed_docx(source)
    assert main(["mask", str(source)]) == 0
    masked, vault = tmp_path / "a.masked.docx", tmp_path / "a.vault"
    xml = _all_xml(masked)
    for secret in ["Айгуль", "Борис", "petrov@", "77011234567"]:
        assert secret not in xml, secret
        assert secret.encode() not in vault.read_bytes(), secret

    args = ["unmask", str(masked), "--vault", str(vault)] + (["--restore-meta"] if restore else [])
    assert main(args) == 0
    assert "Маркеров из vault нет" not in capsys.readouterr().out
    result = _meta(tmp_path / "a.restored.docx")
    if restore:
        assert result == _meta(source)
    else:
        assert result == _meta(masked)
        assert [a for a, _ in result[0]] == ["Author-1", "Author-2"]
        assert all(link.startswith("https://removed.invalid/") for link in result[1])


def test_unencrypted_vault_keeps_no_metadata(tmp_path):
    source = tmp_path / "a.docx"
    _make_reviewed_docx(source)
    assert main(["mask", str(source), "--no-encrypt"]) == 0
    text = (tmp_path / "a.vault").read_text(encoding="utf-8")
    assert "Айгуль" not in text and "mailto:" not in text


@pytest.mark.parametrize("amount", [
    "25 500 000 (двадцать пять миллионов пятьсот тысяч) тенге",
    "25\u00a0500\u00a0000 тенге",
    "7 100 000,00 тенге",
    "21 300 USD",
    "3 250 000 ₸",
    "111 222 тенге",
    "9 876 543 KZT",
    "9 876 543 теңге",
    "USD 12,800.00",
    "5 000 тенге (пять тысяч тенге)",
])
def test_money(amount):
    text = f"Сумма: {amount} без НДС."
    masked, mapping = engine.Anonymizer().anonymize(text)
    assert masked == "Сумма: [[MONEY_AMOUNT_1]] без НДС."
    assert engine.deanonymize(masked, mapping) == text


def test_amount_repeated_without_currency():
    masked, _ = engine.Anonymizer().anonymize("Итого 7 100 000 тенге.\nЦена\t7 100 000")
    assert "100" not in masked


@pytest.mark.parametrize("text, expected", [
    ("Банк (адрес: г. Алматы, ул. Абая, 10) далее текст.", "Банк (адрес: [[ADDRESS_1]]) далее текст."),
    ("Адрес: пр. Достык, 5 (блок Б)", "Адрес: [[ADDRESS_1]]"),
    ("Адрес: ул. Абая, 10\r\nДиректор", "Адрес: [[ADDRESS_1]]\r\nДиректор"),
    ("г. Астана, ул. Сыганак, здание 5/1, н.п. 3а, БЦ «Пример Тауэр».", "[[ADDRESS_1]]."),
    ("ул. Сыганак 10 БЦ «Пример», оплата", "[[ADDRESS_1]], оплата"),
])
def test_address_boundaries(text, expected):
    assert engine.Anonymizer().anonymize(text)[0] == expected


@pytest.mark.parametrize("text", [
    "Исх. № 01-15/234", "Исх.№234", "платежное поручение № 1587", "платежным поручением № 42",
    "Вх. № 77", "шығ. № 15/2",
])
def test_document_numbers(text):
    masked, mapping = engine.Anonymizer().anonymize(text)
    assert "[[CONTRACT_NO_1]]" in masked
    assert engine.deanonymize(masked, mapping) == text


@pytest.mark.parametrize("encoding", ["utf-16", "utf-8", "cp1251"])
def test_text_encodings_are_masked(tmp_path, monkeypatch, encoding):
    monkeypatch.setenv("LEGAL_ANON_PASSWORD", "secret")
    source = tmp_path / "a.txt"
    source.write_bytes("ИИН 900515300123".encode(encoding))
    assert main(["mask", str(source)]) == 0
    assert (tmp_path / "a.masked.txt").read_bytes().decode(encoding) == "ИИН [[IIN_1]]"


def test_binary_like_text_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGAL_ANON_PASSWORD", "secret")
    source = tmp_path / "a.txt"
    source.write_bytes("ИИН 900515300123".encode("utf-16-le"))
    assert main(["mask", str(source)]) == 1
    assert not (tmp_path / "a.masked.txt").exists()


def test_docx_hidden_places_are_masked(tmp_path, monkeypatch):
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls

    monkeypatch.setenv("LEGAL_ANON_PASSWORD", "secret")
    source = tmp_path / "a.docx"
    document = docx.Document()
    document.add_paragraph("Текст")
    settings = document.settings.element
    settings.append(parse_xml(f'<w:docVars {nsdecls("w")}><w:docVar w:name="x" w:val="ИИН 900515300123"/></w:docVars>'))
    body = document.element.body
    body.insert(0, parse_xml(
        f'<w:sdt {nsdecls("w")}><w:sdtPr><w:alias w:val="Иванов И.И."/><w:dropDownList>'
        '<w:listItem w:displayText="Петров П.П." w:value="900515300124"/></w:dropDownList></w:sdtPr>'
        "<w:sdtContent><w:p/></w:sdtContent></w:sdt>"))
    body.insert(0, parse_xml(
        f'<w:p {nsdecls("w")} xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
        'xmlns:v="urn:schemas-microsoft-com:vml"><m:oMath><m:r><m:t>900515300125</m:t></m:r></m:oMath>'
        '<w:r><w:pict><v:shape><v:textpath string="Сидоров С.С."/></v:shape></w:pict></w:r></w:p>'))
    document.part.relate_to("file:///C:/Users/nurlan.a/t.dotx", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/attachedTemplate", is_external=True)
    document.save(source)
    assert main(["mask", str(source)]) == 0
    xml = _all_xml(tmp_path / "a.masked.docx")
    for secret in ["90051530012", "Иванов", "Петров", "Сидоров", "nurlan"]:
        assert secret not in xml, secret
