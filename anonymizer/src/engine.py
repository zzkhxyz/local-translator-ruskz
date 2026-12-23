"""anonymize() / deanonymize() и хранение карты замен (vault)."""
import base64
import json
import os
from pathlib import Path

import regex
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from presidio_analyzer import RecognizerResult
from presidio_anonymizer import AnonymizerEngine
from presidio_anonymizer.entities import OperatorConfig

from .recognizers_kz import build_recognizers

# Терпим к тому, что LLM могла сделать с маркером: markdown-экранирование, пробелы, одна скобка
MARKER = regex.compile(
    r"(?:\\?\[){1,2}\s*([A-Z]+(?:\\?_[A-Z]+)*)\\?_(\d+)\s*(?:\\?\]){1,2}"
)
_MAGIC = b"LAV1"
_SURNAME_FROM_INITIALS = regex.compile(r"^(?:\p{Lu}\.\s?){0,2}(\p{Lu}[\p{Ll}\-]{2,})(?:\s+(?:\p{Lu}\.\s?){1,2})?$")


_BARE_AMOUNT = regex.compile(r"\d[\d \u00a0\u202f.,']*\d")


class VaultError(Exception):
    pass


class Anonymizer:
    def __init__(self, terms=()):
        self.recognizers = build_recognizers()
        self.terms = [t.strip() for t in terms if t.strip()]

    # --- поиск --------------------------------------------------------------

    def _detect(self, text):
        spans = []  # (start, end, entity, score)
        for rec in self.recognizers:
            for res in rec.analyze(text, rec.supported_entities):
                spans.append((res.start, res.end, res.entity_type, res.score))
        for m in MARKER.finditer(text):  # «[[X_1]]» из самого документа не должен спутаться с нашим
            spans.append((m.start(), m.end(), "LITERAL", 2.0))
        for term in self.terms:
            for m in _literal(term, ignore_case=True).finditer(text):
                spans.append((m.start(), m.end(), "CUSTOM", 1.5))
        return spans

    def find(self, texts):
        """Для каждого фрагмента — непересекающиеся (start, end, entity).

        Найденное где-либо значение ищется затем во всех фрагментах:
        номер или фамилия без ключевого слова рядом тоже должны скрыться.
        """
        detected = [self._detect(t) for t in texts]
        known = {}
        for text, spans in zip(texts, detected):
            for start, end, entity, score in spans:
                value = text[start:end].strip()
                if len(value) >= 4 and entity != "LITERAL":
                    known.setdefault(value, (entity, score))
                if entity == "MONEY_AMOUNT":
                    # та же сумма в ячейке таблицы часто стоит без валюты
                    number = _BARE_AMOUNT.match(value)
                    if number and sum(c.isdigit() for c in number.group()) >= 5:
                        known.setdefault(number.group(), (entity, 0.5))
                if entity == "PERSON":
                    surname = _SURNAME_FROM_INITIALS.match(value)
                    if surname:
                        known.setdefault(surname.group(1), (entity, 0.5))

        patterns = [(_literal(v), e, s) for v, (e, s) in known.items()]
        result = []
        for text, spans in zip(texts, detected):
            for pattern, entity, score in patterns:
                spans += [(m.start(), m.end(), entity, score) for m in pattern.finditer(text)]
            result.append(_merge(text, spans))
        return result

    # --- замена -------------------------------------------------------------

    def anonymize_many(self, texts):
        """Возвращает [(spans с маркерами)], карту {маркер: значение}."""
        mapping, by_value, counters, planned = {}, {}, {}, []
        for text, spans in zip(texts, self.find(texts)):
            out = []
            for start, end, entity in spans:
                value = text[start:end]
                marker = by_value.get(value)
                if marker is None:
                    counters[entity] = counters.get(entity, 0) + 1
                    marker = f"[[{entity}_{counters[entity]}]]"
                    by_value[value] = marker
                    mapping[marker] = value
                out.append((start, end, marker))
            planned.append(out)
        return planned, mapping

    def anonymize(self, text):
        planned, mapping = self.anonymize_many([text])
        return replace_spans(text, planned[0]), mapping


def _literal(value, ignore_case=False):
    body = r"\s+".join(regex.escape(part) for part in value.split())
    left = r"(?<!\w)" if value[:1].isalnum() else ""
    right = r"(?!\w)" if value[-1:].isalnum() else ""
    return regex.compile(left + body + right, regex.IGNORECASE if ignore_case else 0)


def _merge(text, spans):
    """Пересекающиеся находки объединяются (а не отбрасываются), чтобы не оставить хвостов."""
    merged = []  # [start, end, entity, score]
    for start, end, entity, score in sorted(spans, key=lambda s: (s[0], -s[1])):
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        if start >= end:
            continue
        if merged and start < merged[-1][1]:
            last = merged[-1]
            covers = end - start > last[1] - last[0]
            last[1] = max(last[1], end)
            if score > last[3] or (score == last[3] and covers):
                last[2], last[3] = entity, score
        else:
            merged.append([start, end, entity, score])
    return [(s, e, ent) for s, e, ent, _ in merged]


def replace_spans(text, spans):
    """Замена через presidio-anonymizer.

    Тип сущности уникален для каждого вхождения, иначе Presidio склеивает
    соседние находки одного типа и карта замен перестаёт совпадать.
    """
    if not spans:
        return text
    results = [RecognizerResult(f"S{i}", s, e, 1.0) for i, (s, e, _) in enumerate(spans)]
    operators = {
        f"S{i}": OperatorConfig("replace", {"new_value": new}) for i, (_, _, new) in enumerate(spans)
    }
    return AnonymizerEngine().anonymize(text=text, analyzer_results=results, operators=operators).text


def marker_spans(text, mapping):
    """Замены для восстановления + список маркеров, которых нет в vault."""
    spans, unknown = [], []
    for m in MARKER.finditer(text):
        marker = f"[[{m.group(1).replace(chr(92), '')}_{m.group(2)}]]"
        if marker in mapping:
            spans.append((m.start(), m.end(), mapping[marker]))
        else:
            unknown.append(m.group())
    return spans, unknown


def deanonymize(text, mapping):
    spans, _ = marker_spans(text, mapping)
    for start, end, value in reversed(spans):
        text = text[:start] + value + text[end:]
    return text


# --- vault ------------------------------------------------------------------

def _key(password, salt):
    kdf = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1)
    return base64.urlsafe_b64encode(kdf.derive(password.encode("utf-8")))


def save_vault(path, mapping, password=None, meta=None):
    """password=None — открытый JSON (только по явному --no-encrypt).

    meta (авторы, mailto:/tel: ссылки) пишется только в зашифрованный vault.
    """
    content = {"version": 1, "map": mapping}
    if meta and password is not None:
        content["meta"] = meta
    data = json.dumps(content, ensure_ascii=False, indent=2).encode("utf-8")
    if password is not None:
        salt = os.urandom(16)
        data = _MAGIC + salt + Fernet(_key(password, salt)).encrypt(data)
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def is_encrypted(path):
    with open(path, "rb") as fh:
        return fh.read(4) == _MAGIC


def load_vault(path, password=None):
    return read_vault(path, password)["map"]


def read_vault(path, password=None):
    data = Path(path).read_bytes()
    if data.startswith(_MAGIC):
        if password is None:
            raise VaultError("Vault зашифрован — нужен пароль.")
        try:
            data = Fernet(_key(password, data[4:20])).decrypt(data[20:])
        except InvalidToken:
            raise VaultError("Неверный пароль или повреждённый vault.") from None
    return json.loads(data.decode("utf-8"))
