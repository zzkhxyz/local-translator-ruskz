"""CLI: python -m src.cli mask|unmask ..."""
import argparse
import collections
import getpass
import os
import sys
import zipfile
from pathlib import Path
from urllib.parse import unquote

from lxml import etree

from . import engine
from .docx_handler import REMOVED_LINK, Docx

PASSWORD_ENV = "LEGAL_ANON_PASSWORD"


class CliError(Exception):
    pass


def _read_text(path):
    data = Path(path).read_bytes()
    # cp1251 «читает» почти любые байты: без этой проверки UTF-16 прошёл бы необезличенным
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = data.decode("utf-16")
        except UnicodeDecodeError:
            text = "\0"
        if "\0" not in text:
            return text, "utf-16"
    if b"\0" in data:
        raise CliError("Неподдерживаемая кодировка (нужна UTF-8, UTF-16 с BOM или Windows-1251).")
    for encoding in ("utf-8-sig" if data.startswith(b"\xef\xbb\xbf") else "utf-8", "cp1251"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise CliError("Не удалось определить кодировку (нужна UTF-8 или Windows-1251).")


def _kind(path):
    suffix = Path(path).suffix.lower()
    if suffix not in (".txt", ".docx", ".md"):
        raise CliError(f"Поддерживаются только .docx, .txt и .md, а не «{suffix}».")
    return "docx" if suffix == ".docx" else "text"


def _check_target(path, source, force):
    if Path(path).resolve() == Path(source).resolve():
        raise CliError("Выходной файл совпадает с входным.")
    if Path(path).exists() and not force:
        raise CliError(f"Файл уже существует: {path} (перезаписать: --force).")


def _password(confirm):
    password = os.environ.get(PASSWORD_ENV)
    if password:
        return password
    if not sys.stdin.isatty():
        raise CliError(f"Задайте пароль vault в переменной {PASSWORD_ENV}.")
    password = getpass.getpass("Пароль vault: ")
    if not password:
        raise CliError("Пустой пароль не допускается.")
    if confirm and getpass.getpass("Повторите пароль: ") != password:
        raise CliError("Пароли не совпадают.")
    return password


def mask(args):
    source = Path(args.input)
    kind = _kind(source)
    output = Path(args.output or source.with_name(f"{source.stem}.masked{source.suffix}"))
    vault = Path(args.vault or source.with_name(f"{source.stem}.vault"))
    _check_target(output, source, args.force)
    _check_target(vault, source, args.force)  # потерянный vault = необратимая потеря данных

    terms = _read_text(args.dict)[0].splitlines() if args.dict else []
    terms = [t for t in terms if not t.lstrip().startswith("#")]
    anonymizer = engine.Anonymizer(terms)
    password = None if args.no_encrypt else _password(confirm=True)

    if kind == "text":
        text, encoding = _read_text(source)
        masked, mapping = anonymizer.anonymize(text)
        engine.save_vault(vault, mapping, password)
        output.write_bytes(masked.encode(encoding))
        warnings, meta = [], {}
    else:
        doc = Docx(source)
        authors = doc.scrub_metadata()
        segments = doc.segments()
        links = list(doc.external_links())
        texts = [s.text for _, s in segments] + [unquote(r.get("Target")) for _, r in links]
        planned, mapping = anonymizer.anonymize_many(texts)
        for (name, segment), spans in zip(segments, planned):
            if spans:
                segment.apply(spans)
                doc.touch(name)
        contacts = {}  # оригинальная ссылка -> заглушка
        for (name, rel), spans in zip(links, planned[len(segments):]):
            target = rel.get("Target")
            if target.lower().startswith(("mailto:", "tel:", "file:", "\\\\")):
                rel.set("Target", contacts.setdefault(target, f"{REMOVED_LINK}{len(contacts) + 1}"))
                doc.touch(name)
            elif spans:
                rel.set("Target", REMOVED_LINK)
                doc.touch(name)
        meta = {}
        if authors:
            meta["authors"] = authors
        if contacts:
            meta["links"] = {stub: target for target, stub in contacts.items()}
        _verify_no_leaks(doc, mapping)
        # значения, встреченные только в адресах ссылок, в тексте маркеров не имеют
        in_text = {marker for spans in planned[: len(segments)] for _, _, marker in spans}
        mapping = {marker: value for marker, value in mapping.items() if marker in in_text}
        warnings = doc.warnings()
        engine.save_vault(vault, mapping, password, meta)  # сначала vault: без него маски бесполезны
        doc.save(output)

    counts = collections.Counter(marker[2:-2].rsplit("_", 1)[0] for marker in mapping)
    print(f"Обезличенный файл: {output}")
    print(f"Vault ({'БЕЗ шифрования' if password is None else 'зашифрован'}): {vault}")
    print("Уникальных значений: " + (", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "0"))
    if meta:
        if password is None:
            print("Авторы и mailto:/tel: ссылки НЕ сохранены (--no-encrypt): --restore-meta их не вернёт.")
        else:
            print("Авторы и mailto:/tel: ссылки сохранены в vault (вернуть: unmask --restore-meta).")
    for warning in warnings:
        print(f"ВНИМАНИЕ: {warning}")
    print("Перед отправкой в LLM просмотрите результат: правила не гарантируют 100% полноты.")


def _verify_no_leaks(doc, mapping):
    """Если исходное значение уцелело где-то в пакете, файл не выдаём."""
    values = [(m, v) for m, v in mapping.items() if len(v) >= 6]
    for text in doc.raw_strings():
        for marker, value in values:
            if engine._literal(value).search(text):
                raise CliError(f"Значение {marker} осталось в служебной части документа — файл не создан.")


def unmask(args):
    source = Path(args.input)
    kind = _kind(source)
    stem = source.stem.removesuffix(".masked")
    output = Path(args.output or source.with_name(f"{stem}.restored{source.suffix}"))
    _check_target(output, source, args.force)
    password = _password(confirm=False) if engine.is_encrypted(args.vault) else None
    content = engine.read_vault(args.vault, password)
    mapping, meta = content["map"], content.get("meta", {})
    if args.restore_meta and kind != "docx":
        raise CliError("--restore-meta работает только с .docx.")

    used, unknown = set(), []

    def plan(text):
        spans, missing = engine.marker_spans(text, mapping)
        unknown.extend(missing)
        used.update(value for _, _, value in spans)
        return spans

    if kind == "text":
        text, encoding = _read_text(source)
        plan(text)
        restored = engine.deanonymize(text, mapping)
        try:
            data = restored.encode(encoding)
        except UnicodeEncodeError:  # LLM добавила символы вне cp1251
            data = restored.encode("utf-8")
        output.write_bytes(data)
    else:
        doc = Docx(source)
        for name, segment in doc.segments():
            spans = plan(segment.text)
            if spans:
                segment.apply(spans)
                doc.touch(name)
        if args.restore_meta:
            if meta:
                authors, links = doc.restore_metadata(meta)
                print(f"Восстановлено авторов: {authors}, ссылок mailto:/tel:: {links}")
            else:
                print("ВНИМАНИЕ: в этом vault нет авторов и ссылок — заглушки оставлены.")
        doc.save(output)

    print(f"Восстановленный файл: {output}")
    absent = sum(value not in used for value in mapping.values())
    if absent:
        print(f"Маркеров из vault нет в тексте: {absent} (LLM могла их убрать или переписать).")
    if unknown:
        print("ВНИМАНИЕ: неизвестные маркеры оставлены как есть: " + ", ".join(sorted(set(unknown))))


def build_parser():
    parser = argparse.ArgumentParser(
        prog="legal-anonymizer", description="Локальное обезличивание юридических документов (RU/KZ)."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    m = commands.add_parser("mask", help="заменить данные маркерами")
    m.add_argument("input")
    m.add_argument("-o", "--output")
    m.add_argument("--vault")
    m.add_argument("--dict", help="свой словарь: по одному значению на строку")
    m.add_argument("--no-encrypt", action="store_true", help="vault открытым JSON (не рекомендуется)")
    m.add_argument("--force", action="store_true")
    m.set_defaults(func=mask)

    u = commands.add_parser("unmask", help="вернуть данные по vault")
    u.add_argument("input")
    u.add_argument("--vault", required=True)
    u.add_argument("-o", "--output")
    u.add_argument("--force", action="store_true")
    u.add_argument(
        "--restore-meta", action="store_true",
        help="вернуть авторов примечаний/правок и ссылки mailto:/tel: (только .docx)",
    )
    u.set_defaults(func=unmask)
    return parser


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except (CliError, engine.VaultError, OSError, zipfile.BadZipFile, etree.XMLSyntaxError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
