from collections import Counter, OrderedDict
from functools import lru_cache
import json
import logging
import os
from pathlib import Path
import re
from threading import Lock

from fastapi import HTTPException
from razdel import sentenize
from legal_forms import waybill, fixed_legal_label, normalize_bureaucratic_terms
from technical_text import (
    NAMED_ACRONYMS, TECHNICAL_FIELDS, acronym_case, canonical_reference, expand_acronym_context,
    expand_technical_shorthand, fixed_technical_label, literal_fields, localize_reference, map_unprotected,
    normalize_technical_terms, protect_abbreviation_dots, phone_extension, split_numbered_line,
    technical_fields, technical_term_issues,
)

model_path = Path(os.environ.get("TRANSLATOR_MODEL", Path(__file__).with_name("model")))
engine_load_lock = Lock()
phrase_cache = OrderedDict()
number_pattern = re.compile(
    r"(?<!\d)[+−-]?(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d+)?"
    r"|\d+(?:[./:,]\d+)*)"
)
reference_pattern = re.compile(
    r"https?://[^\s<>«»()]+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}"
    rf"|{TECHNICAL_FIELDS}"
    r"|(?<![\w-])(?=[A-Z\d-]*[A-Z])(?=[A-Z\d-]*\d)[A-Z\d]+(?:-[A-Z\d]+)*(?!\w)"
)
iban_pattern = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}(?!\w)")
inclusive_range = re.compile(
    r"\bне ранее (\d{2}\.\d{2}\.\d{4}) и не позднее (\d{2}\.\d{2}\.\d{4})", re.IGNORECASE
)
date_sentence_boundary = re.compile(
    r"(?<=г\.)\s+(?=(?:Ответ|Срок|Письмо|Согласно|Если|Документы|При|После|Отправьте)\b)"
)
latin_word = re.compile(r"\b[A-Za-z]{3,}\b")
mixed_script_word = re.compile(
    r"\b(?=[^\W\d_]*[A-Za-z])(?=[^\W\d_]*[А-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі])[^\W\d_]+\b"
)
repeat_phrase = re.compile(
    r"(?<!\w)([^\W\d_]+(?:\s+[^\W\d_]+){0,5})(?:[,;.!?]?\s+\1){2,}\b"
    r"|(?<!\w)(\w+\s+\w+\s+\w+)(?:\s+\2){2,}\b",
    re.IGNORECASE,
)
mixed_word = re.compile(r"\b[А-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІіIi]+\b")
sentence_end = re.compile(r"""[.!?…][»”"')\]]*$|[»”]$""")
incomplete_sentence = "пропущен конец предложения"
legal_terms = (
    (r"(?<!не )\bзапрещен[аоы]?\b|(?<!не )\bзапрещается\b", r"тыйым\s+сал(?!ынба|ма)|рұқсат\s+етілм|жол\s+берілм|болмайды"),
    (r"\bне\s+подписывайте\b", r"қол\s+қойма|қол\s+қоюға\s+болмай"),
    (r"\bне\s+отправляйте\b", r"жіберме|жолдама|жөнелтпе|жіберуге\s+болмай"),
    (r"\bне\s+обязан[аоы]?\b", r"міндетті\s+емес|міндеті\s+жоқ"),
    (r"(?<!не )\bвправе\b", r"\bқұқылы\b(?!\s+емес)|құқы\w*\s+бар|қақысы\s+бар"),
    (r"\bне\s+подлеж(?:ит|ат)\s+разглашению\b", r"жария\s+етілме|жариялауға\s+болмай|жария\s+етуге\s+жатпай|ашылма"),

    (r"\bзадолженност\w*", r"берешек|берешег|қарыз|борыш"),
    (r"\bсудебн\w+\s+расход\w*", r"сот\w*\s+шығы[нс]"),
    (r"\bсанкци\w*", r"санкци\w*"),
    (r"\bнеустойк\w*", r"тұрақсыздық\s+айыб|өсімпұл|айыпақы"),
    (r"\bпросто[йяею]\b", r"тоқта(?:п|у|ған|са)|тұрып қал|іркіліс|жұмыс\w*\s+істеме|жұмыс\w*\s+үзіліс"),
    (r"\bне вправе\b", r"құқылы\s+емес|қақысы\s+жоқ|құқы\w*\s+жоқ"),
    (r"\bне освобождает\b", r"босатпай"),
    (r"\b(?:ответственност\w+\s+солидарно|солидарн\w+\s+ответственност\w*)\b",
     r"ортақтас\w*"),
    (r"\bисполнительн\w+\s+документ\w*", r"атқарушылық\s+құжат"),
    (r"\bрассмотреть\s+ходатайство\s+по\s+существу\b", r"өтінішхат"),
    (r"\bне означает\b", r"білдірмей|дегенді\s+білдірмей"),
    (r"\bне позднее\b", r"кешіктір|кеш\s+емес|дейін|кешігуге\s+болмай"),
    (r"\bне ранее\b", r"ерте|бұрын\s+емес"),
    (r"\bне рассматривается\b", r"қаралмай|қарауға\s+жатпай"),
    (r"\bне приостанавливает исполнение\b",
     r"орында\w*[^.!?,;]{0,55}(?:тоқтатпай|тоқтата\s+тұрмай|тоқтата\s+тұруға\s+әкелмей)"),
    (r"\bне удаляйте\b", r"өшірме|жойма|жоюға\s+болмай|өшіруге\s+болмай"),
    (r"\bне (?:прикладывайте|прикрепляйте|добавляйте во вложение)\b", r"тіркеме|қоспа|қоса\s+берме"),
    (r"\bне перечисляйте\b", r"аударма|аударуға\s+болмай|аударуға\s+жол\s+берілмей"),
    (r"\bне (?:отключайте|выключайте)\b", r"өшірме|ажыратпа|сөндірме|тоқтатпа|өшіруге\s+болмай"),
    (r"\bне включен[аоы]?\b", r"кірмей|қосылма|енгізілме|қамтылма"),
    (r"\bпроверки инженером\b", r"инженер"),
    (r"\bпроверки специалистом\b", r"маман"),
    (r"\bпроверки комиссией\b", r"комиссия"),
    (r"\bбанковск\w+\s+гаранти\w*", r"банк\w*\s+кепіл"),
    (r"\b(?:только после|только затем)\b", r"ғана|тек"),
    (r"(?<!\w)а не частично\b", r"ішінара\s+емес|ішінара\s+болма"),
)


def map_prose(text, transform, references=lambda value: value, *, pattern=reference_pattern):
    return map_unprotected(text, pattern, transform, references)


def normalize_kazakh(text):
    return map_prose(text, _normalize_prose, localize_reference)


def _normalize_prose(text):
    text = mixed_word.sub(
        lambda match: match[0].translate(str.maketrans("iI", "іІ"))
        if re.search(r"[А-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі]", match[0]) else match[0], text,
    )
    text = re.sub(r"\b(?:No|Nº|N°)\s*(?=\d)", "№ ", text)
    return re.sub(r"(?<=[А-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі])\.(?=\d{2}\.\d{2}\.\d{4})", ". ", text)


engine_device = None


def ct2_path():
    """Fast export of the current weights. Its name follows the model so a stale export is never picked up."""
    configured = os.environ.get("TRANSLATOR_CT2_MODEL")
    return Path(configured) if configured else model_path.with_name(model_path.name + "-ct2")


def engine_backend():
    if (os.environ.get("TRANSLATOR_BACKEND") != "pytorch" and not os.environ.get("TRANSLATOR_ADAPTER")
            and (ct2_path() / "model.bin").is_file()):
        return "ctranslate2"
    return "pytorch"


def model_present():
    if engine_backend() == "ctranslate2":
        return True
    return (model_path / "model.safetensors").is_file()


def ct2_translator(path, threads):
    global engine_device
    import ctranslate2

    if os.environ.get("TRANSLATOR_DEVICE") != "cpu" and ctranslate2.get_cuda_device_count():
        try:
            engine = ctranslate2.Translator(path, device="cuda", compute_type="float16")
            # CUDA libraries load on first use, so probe before serving requests.
            engine.translate_batch([["</s>"]], max_decoding_length=1)
            engine_device = "cuda"
            return engine
        except (RuntimeError, ValueError):
            logging.getLogger(__name__).warning("CUDA is unavailable, translating on CPU.", exc_info=True)
    engine_device = "cpu"
    return ctranslate2.Translator(path, device="cpu", compute_type="int16", intra_threads=threads)


@lru_cache(maxsize=1)
def load_engine():
    global engine_device
    phrase_cache.clear()
    threads = runtime_limit("TRANSLATOR_THREADS", 2, 8)
    if engine_backend() == "ctranslate2":
        from transformers import AutoTokenizer

        path = str(ct2_path())
        tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True)
        return None, tokenizer, ct2_translator(path, threads)
    if os.environ.get("TRANSLATOR_CT2_MODEL") and os.environ.get("TRANSLATOR_ADAPTER"):
        raise HTTPException(503, "Для CTranslate2 укажите модель с уже объединёнными весами.")
    if not (model_path / "model.safetensors").is_file():
        raise HTTPException(503, "Файлы модели не найдены.")
    import torch
    from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

    torch.set_num_threads(threads)
    tokenizer = AutoTokenizer.from_pretrained(model_path, local_files_only=True)
    model = AutoModelForSeq2SeqLM.from_pretrained(
        model_path, local_files_only=True, use_safetensors=True,
    )
    adapter_path = os.environ.get("TRANSLATOR_ADAPTER")
    if adapter_path:
        if not (Path(adapter_path) / "adapter_model.safetensors").is_file():
            raise HTTPException(503, "Файл весов адаптера не найден.")
        from peft import PeftModel

        model = PeftModel.from_pretrained(model, adapter_path, local_files_only=True)
        model = model.merge_and_unload()
    engine_device = "cpu"
    return torch, tokenizer, model.eval()


def runtime_limit(name, default, limit, *, minimum=1):
    try:
        value = int(os.environ.get(name, default))
    except ValueError:
        return default
    return min(limit, max(minimum, value))


def ready_engine():
    with engine_load_lock:
        return load_engine()


def numeric_fields(text):
    return Counter(
        re.sub(r"\s", "", value).replace("−", "-").replace(",", ".")
        for value in number_pattern.findall(text)
    )


def protected_fields(text):
    references = Counter(canonical_reference(match[0]) for match in reference_pattern.finditer(text))
    return numeric_fields(reference_pattern.sub(" ", text)) + references


def missing_sentence_end(source, result):
    return (sentence_end.search(reference_pattern.sub(" ", source).rstrip())
            and not sentence_end.search(reference_pattern.sub(" ", result).rstrip()))


def quality_issues(source, result):
    notes = missing_legal_terms(source, result) + technical_term_issues(source, result)
    if missing_sentence_end(source, result):
        notes.append(incomplete_sentence)
    source_letters = sum(char.isalpha() for char in source)
    if source_letters >= 20 and not .4 <= len(result.strip()) / len(source.strip()) <= 2.2:
        notes.append("подозрительная длина")
    if repeat_phrase.search(result) and not repeat_phrase.search(source):
        notes.append("повтор фразы")
    expected = {word.casefold() for word in latin_word.findall(reference_pattern.sub(" ", source))}
    actual = {word.casefold() for word in latin_word.findall(reference_pattern.sub(" ", result))}
    source_mixed = {word.casefold() for word in mixed_script_word.findall(reference_pattern.sub(" ", source))}
    result_mixed = {word.casefold() for word in mixed_script_word.findall(reference_pattern.sub(" ", result))}
    if actual - expected or result_mixed - source_mixed:
        notes.append("неожиданная латиница")
    if source_letters >= 12 and re.search(r"[А-Яа-яЁё]", source) and source.casefold() == result.casefold():
        notes.append("фрагмент остался без перевода")
    if any(source.count(a) == source.count(b) and result.count(a) != result.count(b) for a, b in ("()", "[]", "«»")):
        notes.append("незакрытые скобки или кавычки")
    return notes


def missing_legal_terms(source, translation):
    missing = [match.group() for pattern, equivalent in legal_terms
               if (match := re.search(pattern, source, re.IGNORECASE))
               and not re.search(equivalent, translation, re.IGNORECASE)]
    if waybill(source) and not re.search(r"\bжүкқұжат", translation, re.IGNORECASE):
        missing.append("накладная")
    if re.search(r"\bштрафн\w+\s+санкци\w*", source, re.IGNORECASE) and re.search(r"\bайыппұл", translation, re.IGNORECASE):
        missing = [term for term in missing if not term.casefold().startswith("санкци")]
    for limit in re.finditer(r"\bне\s+более\s+(\d+(?:[.,]\d+)?)\s*(?:%|процент\w*\b)", source, re.IGNORECASE):
        value = r"[.,]".join(map(re.escape, re.split(r"[.,]", limit[1])))
        percent = rf"(?<![\d.,]){value}\s*(?:%|пайыз\w*)(?:[-‑–]\w+)?"
        if not re.search(rf"{percent}\s+(?:аспай|аспауы|артық\s+емес)|(?:ең\s+көбі|көп\s+дегенде)\s+{percent}",
                         translation, re.IGNORECASE):
            missing.append(limit[0])
    # When both monetary bounds occur, their direction matters as much as the digits.
    amount = r"\d+(?:[ \u00a0\u202f]\d{3})*(?:[.,]\d+)?"
    for interval in re.finditer(
            rf"\bпревышает\s+({amount})\s+тенге\s*,\s*но\s+не\s+превышает\s+({amount})\s+тенге",
            source, re.IGNORECASE):
        if re.search(r"\bне\s+$", source[:interval.start()], re.IGNORECASE):
            continue
        lower, upper = (
            r"(?<!\d)" + r"[.,]".join(map(re.escape, re.split(r"[.,]", re.sub(r"\s+", "", value))))
            for value in interval.groups()
        )
        compact = re.sub(r"(?<=\d)[ \u00a0\u202f](?=\d)", "", translation)
        currency = r"\s+теңгеден\s+"
        lower_ok = re.search(rf"{lower}{currency}(?:ас(?:қан|ады|атын|са|ып)|артық|жоғары)(?!\s+(?:жоқ|емес))",
                             compact, re.IGNORECASE)
        upper_ok = re.search(rf"{upper}{currency}(?:аспа|артық\s+емес|жоғары\s+емес|асып\s+кетпе)",
                             compact, re.IGNORECASE)
        if not (lower_ok and upper_ok):
            missing.append("проверить нижний и верхний денежные пределы")
    dates = inclusive_range.search(source)
    if dates and re.search(
        rf"{re.escape(dates[1])}[^.,;:]{{0,35}}{re.escape(dates[2])}[^.,;:]{{0,25}}(?:дейін|аралығында)",
        translation,
    ) and "қоса алғанда" in translation.lower():
        missing = [term for term in missing if term.lower() not in {"не ранее", "не позднее"}]
    downtime = re.search(r"\bпри простое\b[^.,;:]*?\b(?:более|свыше|дольше)\s+(\d+)\s+минут", source, re.IGNORECASE)
    if downtime:
        duration = re.escape(downtime[1]) + r"\s+минут\w*"
        condition = r"тоқта\w*|істеме\w*|тұрып\s+қал\w*|іркіліс"
        # Keep the duration attached to downtime, not to a separate instruction.
        if not re.search(rf"{duration}[^.,;:]{{0,55}}(?:{condition})", translation, re.IGNORECASE):
            missing.append(downtime[0])
    if re.search(r"\b(?:уплачивает|начисляется)\b[^.!?]*\bза день\b", source, re.IGNORECASE):
        if (not re.search(r"әр\s*күн|әрбір\s+(?:(?:күнтізбелік|кешіккен)\s+)?күн|күн\s+сайын", translation, re.IGNORECASE)
                or re.search(r"\bбір\s+күн\s+бұрын\b", translation, re.IGNORECASE)):
            missing.append("за день")
    if (re.search(r"\bдоговор\w*", source, re.IGNORECASE)
            and not re.search(r"\b(?:вклад|депозит)\w*", source, re.IGNORECASE)
            and re.search(r"\bсалым\s+шарт\w*", translation, re.IGNORECASE)):
        missing.append("договор")
    if re.search(r"\bво вложение\b", source, re.IGNORECASE) and re.search(r"\bсалым\w*", translation, re.IGNORECASE):
        missing.append("во вложение")
    if re.search(r"\bпока\b[^.!?]*\bсогласует договор\b", source, re.IGNORECASE):
        if not re.search(r"\bшарт\w*\b.{0,45}\b(?:келіс|бекіт|мақұлда)\w*", translation, re.IGNORECASE):
            missing.append("согласует договор")
    return missing


def clarify_ambiguous_terms(text):
    text = normalize_technical_terms(expand_acronym_context(expand_technical_shorthand(text)))
    text = re.sub(r"\bОбмен журналами транзакций допускается\b",
                  "Обмениваться журналами транзакций разрешено", text, flags=re.IGNORECASE)
    subjects = {"серверов": "серверы не работают", "оборудования": "оборудование не работает",
                "насосов": "насосы не работают",
                "системы": "система не работает"}
    text = re.sub(r"\bпри простое\s+(серверов|оборудования|насосов|системы)\b",
                  lambda match: "если " + subjects[match[1].lower()], text, flags=re.IGNORECASE)
    text = re.sub(r"\bпри простое\b", "при остановке работы", text, flags=re.IGNORECASE)
    text = re.sub(r"\bне перечисляйте\b", "не переводите", text, flags=re.IGNORECASE)
    text = re.sub(r"\bне приостанавливает исполнение\b", "не останавливает исполнение", text, flags=re.IGNORECASE)
    text = re.sub(r"\bне прикладывайте договор\b", "не включайте договор в письмо", text, flags=re.IGNORECASE)
    text = re.sub(r"\bне добавляйте во вложение\b", "не прикрепляйте к письму", text, flags=re.IGNORECASE)
    text = re.sub(r"\bпока руководитель не согласует договор\b",
                  "до того, как руководитель одобрит договор", text, flags=re.IGNORECASE)
    reviewers = {"инженером": "инженер", "специалистом": "специалист", "комиссией": "комиссия"}
    text = re.sub(r"\bдо завершения проверки (инженером|специалистом|комиссией)\b",
                  lambda match: f"пока {reviewers[match[1].lower()]} не завершит проверку",
                  text, flags=re.IGNORECASE)
    text = re.sub(r"(\b(?:уплачивает|начисляется)\b[^.!?]*)\bза день\b",
                  r"\1за каждый день просрочки", text, flags=re.IGNORECASE)
    return inclusive_range.sub(r"в период с \1 по \2 включительно", text)


def preserve_inclusive_end_date(source, candidate):
    dates = inclusive_range.search(source)
    if not dates or "қоса алғанда" in candidate.lower():
        return candidate
    return re.sub(
        rf"({re.escape(dates[1])}\s*[–—-]\s*{re.escape(dates[2])})(?=\s+аралығында)",
        r"\1 (қоса алғанда)", candidate, count=1,
    )


def mask_long_identifiers(text, *, all_fields=False, technical_only=False, keep_named=False):
    slots = {}

    def replace(match):
        number = 731 + len(slots)
        while str(number) in text or str(number) in slots:
            number += 1
        value = match[0]
        slots[str(number)] = value.replace("доб.", "қос.") if phone_extension.fullmatch(value) else value
        return str(number)

    if not all_fields:
        # Do not replace substrings inside URLs or email addresses.
        parts = []
        offset = 0
        for item in reference_pattern.finditer(text):
            if keep_named and item[0] in NAMED_ACRONYMS:
                continue
            if technical_fields.fullmatch(item[0]) or (not technical_only and iban_pattern.fullmatch(item[0])):
                parts.extend((text[offset:item.start()], replace(item)))
                offset = item.end()
        return "".join([*parts, text[offset:]]), slots
    matches = list(reference_pattern.finditer(text))
    matches.extend(item for item in number_pattern.finditer(text)
                   if not any(ref.start() < item.end() and item.start() < ref.end() for ref in matches))
    parts = []
    offset = 0
    for item in sorted(matches, key=lambda word: word.start()):
        parts.extend((text[offset:item.start()], replace(item)))
        offset = item.end()
    return "".join([*parts, text[offset:]]), slots


def restore_identifiers(text, slots):
    if slots and list(re.findall(rf"(?<!\w)(?:{'|'.join(slots)})(?!\w)", text)) != list(slots):
        return ""
    for slot, original in slots.items():
        sign = r"(?:(?:№|(?i:No|Nº|N°|N))\s*)?" if canonical_reference(original).startswith("№") else ""
        text, count = re.subn(rf"(?<!\w){sign}{slot}(?!\w)", lambda _: original, text)
        if count != 1:
            return ""
    return text


def fixed_payment_instruction(text):
    match = re.fullmatch(
        r"Перечислите\s+([\d\u00a0\u202f ]+(?:[.,]\d+)?)\s+тенге\s+на\s+сч[её]т\s+"
        r"([A-Z]{2}\d{2}[A-Z0-9]{11,30}),\s*код\s+([A-Z][A-Z\d-]+)(\.?)",
        text, re.IGNORECASE,
    )
    if match:
        return f"{match[1]} теңгені {match[2]} шотына аударыңыз, коды {match[3]}{match[4]}"
    penalty = re.fullmatch(
        r"(При просрочке оплаты|При просрочке поставки|За просрочку)\s+"
        r"(исполнитель|подрядчик|поставщик|покупатель|заказчик)\s+уплачивает\s+"
        r"(\d+(?:[,.]\d+)?)\s*%\s*(суммы|цены|стоимости просроченной партии)"
        r"\s+за день(\.?)", text, re.IGNORECASE,
    )
    if penalty:
        context = {"при просрочке оплаты": "Төлем мерзімі өткен жағдайда",
                   "при просрочке поставки": "Жеткізу мерзімі өткен жағдайда",
                   "за просрочку": "Мерзім өткен жағдайда"}[penalty[1].lower()]
        party = {"исполнитель": "Орындаушы", "подрядчик": "Мердігер", "поставщик": "Өнім беруші",
                 "покупатель": "Сатып алушы", "заказчик": "Тапсырыс беруші"}[penalty[2].lower()]
        amount = {"суммы": "соманың", "цены": "бағаның",
                  "стоимости просроченной партии": "мерзімі өткен партия құнының"}[penalty[4].lower()]
        return f"{context} {party} мерзімі өткен әрбір күн үшін {amount} {penalty[3]} %-ын төлейді{penalty[5]}"
    return None


def fixed_attachment_instruction(text):
    match = re.fullmatch(
        r"Приложите\s+(сч[её]т|акт|накладную|копию договора),\s*но\s+не\s+"
        r"(?:добавляйте во вложение|прикладывайте|прикрепляйте)\s+"
        r"(доверенность|копию удостоверения|оригинал договора)(\.?)", text, re.IGNORECASE,
    )
    if not match:
        return None
    included = {"счет": "шотты", "акт": "актіні", "накладную": "жүкқұжатты",
                "копию договора": "шарттың көшірмесін"}[match[1].lower().replace("ё", "е")]
    excluded = {"доверенность": "сенімхатты", "копию удостоверения": "куәліктің көшірмесін",
                "оригинал договора": "шарттың түпнұсқасын"}[match[2].lower()]
    return f"{included.capitalize()} тіркеңіз, бірақ {excluded} қоса тіркемеңіз{match[3]}"


def split_sentences(text):
    text = re.sub(r"\u00ad\s*", "", text)
    result = []
    for boundary in sentenize(protect_abbreviation_dots(text)):
        restored = boundary.text.translate(str.maketrans("\ue000\ue001\ue002", ".!?"))
        result.extend(part.strip() for part in date_sentence_boundary.split(restored)
                      if part.strip())
    return result


def split_long_paragraph(text, tokenizer):
    def fits(value):
        masked, _ = mask_long_identifiers(value, technical_only=True, keep_named=True)
        return len(tokenizer.encode(masked, verbose=False)) <= 384

    text = text.strip()
    if fits(text):
        return [text]
    parts = []
    for sentence in split_sentences(text):
        if fits(sentence):
            parts.append(sentence)
            continue
        # Use offsets so references containing spaces stay in one chunk.
        protected = list(reference_pattern.finditer(sentence))
        words = []
        end = 0
        for match in protected:
            words.extend((end + part.start(), end + part.end()) for part in re.finditer(r"\S+", sentence[end:match.start()]))
            words.append(match.span())
            end = match.end()
        words.extend((end + part.start(), end + part.end()) for part in re.finditer(r"\S+", sentence[end:]))
        chunk = []
        for start, end in words:
            candidate = sentence[chunk[0][0] if chunk else start:end]
            if not fits(candidate):
                if not chunk or not fits(sentence[start:end]):
                    raise HTTPException(422, "В документе есть слишком длинная последовательность без пробелов.")
                parts.append(sentence[chunk[0][0]:chunk[-1][1]])
                chunk = []
            chunk.append((start, end))
        if chunk:
            parts.append(sentence[chunk[0][0]:chunk[-1][1]])
    return parts


def approved_translations():
    filename = os.environ.get("TRANSLATOR_APPROVED_TRANSLATIONS")
    if not filename:
        return {}
    try:
        translations = json.loads(Path(filename).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise HTTPException(503, "Не удалось загрузить утверждённые переводы.") from error
    if not isinstance(translations, dict) or not all(
        isinstance(value, str) and value.strip() for value in translations.values()
    ):
        raise HTTPException(503, "Утверждённые переводы должны быть JSON-словарём непустых строк.")
    return translations


def translate_paragraphs(paragraphs, progress=lambda completed, total: None, *, sentencewise=False, review=None):
    unique = list(dict.fromkeys(paragraphs))
    approved = approved_translations()
    translations = {}
    pending = []
    for text in unique:
        stripped = text.strip()
        fixed = approved.get(stripped)
        if fixed is None and sentencewise and stripped:
            fixed = fixed_legal_label(stripped) or fixed_technical_label(stripped)
            if fixed == stripped:
                fixed = text
        if fixed is not None:
            translations[text] = fixed
        elif re.search(r"[А-Яа-яЁё]", text):
            pending.append(text)
    if not pending:
        return [translations.get(text, text) for text in paragraphs]
    torch, tokenizer, model = ready_engine()
    prefixes = {text: split_numbered_line(text) for text in pending} if sentencewise else {}
    pieces_by_paragraph = {
        text: [piece for sentence in (split_sentences(prefixes[text][1]) if sentencewise else [text])
               for piece in split_long_paragraph(sentence, tokenizer)]
        for text in pending
    }
    # Batch similar lengths to limit decoder padding, then reconstruct original order.
    pieces = list(dict.fromkeys(piece for group in pieces_by_paragraph.values() for piece in group))
    if sentencewise:
        for piece in pieces:
            fixed = (approved.get(piece.strip()) or fixed_payment_instruction(piece)
                     or fixed_attachment_instruction(piece) or fixed_legal_label(piece) or fixed_technical_label(piece))
            if fixed is not None:
                translations[piece] = fixed
            elif not re.search(r"[А-Яа-яЁё]{2}", piece):
                translations[piece] = piece
            elif page_number := re.fullmatch(r"(?:Страница|Стр\.)\s+(\d+)(?:\s+из\s+(\d+))?", piece, re.IGNORECASE):
                translations[piece] = (f"{page_number[2]} беттің {page_number[1]}-беті"
                                       if page_number[2] else f"{page_number[1]}-бет")
        pieces = [piece for piece in pieces if piece not in translations]
    cache_size = runtime_limit("TRANSLATOR_CACHE_SIZE", 0, 8192, minimum=0) if sentencewise else 0
    if cache_size:
        for piece in pieces:
            if piece in phrase_cache:
                translations[piece] = phrase_cache[piece]
                phrase_cache.move_to_end(piece)
        pieces = [piece for piece in pieces if piece not in translations]
    pieces.sort(key=len)
    invalid = set()
    on_gpu = torch is None and engine_device == "cuda"
    batch_size = 32 if on_gpu else runtime_limit("TRANSLATOR_BATCH_SIZE", 8 if torch is None else 4, 16)
    for offset in range(0, len(pieces), batch_size):
        batch = pieces[offset:offset + batch_size]
        prepared = [mask_long_identifiers(model_prose(source),
                                          technical_only=True, keep_named=True) for source in batch]
        decoded = generate_candidates(torch, tokenizer, model, [text for text, _ in prepared], retry=False)
        for source, result, (_, slots) in zip(batch, decoded, prepared, strict=True):
            result = restore_identifiers(result, slots)
            result = finish_translation(source, result) if result else ""
            if not result or (sentencewise and missing_sentence_end(source, result)):
                invalid.add(source)
            translations[source] = source if source in invalid else result
        if sentencewise:
            flagged = [source for source in batch if source in invalid or
                       protected_fields(source) != protected_fields(translations[source])
                       or quality_issues(source, translations[source])]
            retry_candidates(torch, tokenizer, model, flagged, translations, invalid)
            if cache_size:
                for source in batch:
                    result = translations[source]
                    if (len(source) + len(result) <= 4096 and source not in invalid
                            and result != source and protected_fields(source) == protected_fields(result)
                            and not quality_issues(source, result)):
                        phrase_cache[source] = result
                while len(phrase_cache) > cache_size:
                    phrase_cache.popitem(last=False)
        progress(min(offset + len(batch), len(pieces)), len(pieces))
    outputs = []
    for index, text in enumerate(paragraphs):
        pieces_for_text = pieces_by_paragraph.get(text)
        if pieces_for_text is None:
            outputs.append(translations.get(text, text))
            continue
        prefix = prefixes[text][0] if sentencewise else ""
        outputs.append(prefix + " ".join(translations[piece] for piece in pieces_for_text))
        if review is not None:
            fields_changed = any(
                protected_fields(piece) != protected_fields(translations[piece]) for piece in pieces_for_text
            )
            missing = list(dict.fromkeys(
                term for piece in pieces_for_text for term in quality_issues(piece, translations[piece])
            ))
            if any(piece in invalid for piece in pieces_for_text):
                missing.append("модель не завершила перевод")
            if fields_changed or missing:
                review[index] = (fields_changed, missing)
    return outputs


def generate_candidates(torch, tokenizer, model, batch, *, retry):
    if torch is None:
        encoded = tokenizer(batch, verbose=False).input_ids
        maximum = generation_limit(max(map(len, encoded)), retry)
        results = model.translate_batch(
            [tokenizer.convert_ids_to_tokens(ids) for ids in encoded],
            beam_size=6 if retry else 4, num_hypotheses=3 if retry else 1,
            # No n-gram ban: here it forbids legitimate repeats ("міндеттенеді" twice) and the model
            # invents non-words instead. Loops are caught by quality_issues and max_decoding_length.
            repetition_penalty=1 if retry else 1.15,
            max_input_length=0, max_decoding_length=maximum, return_end_token=True,
            max_batch_size=32 if engine_device == "cuda" else 8, min_decoding_length=0,
        )
        decoded = []
        for result in results:
            hypotheses = result.hypotheses
            for tokens in hypotheses:
                ids = tokenizer.convert_tokens_to_ids(tokens)
                decoded.append(tokenizer.decode(ids, skip_special_tokens=True)
                               if completed_sequence(ids, tokenizer.eos_token_id, maximum) else "")
            decoded.extend([""] * ((3 if retry else 1) - len(hypotheses)))
        return decoded
    inputs = tokenizer(batch, padding=True, return_tensors="pt", verbose=False)
    longest = int(inputs.attention_mask.sum(dim=1).max().item())
    maximum = generation_limit(longest, retry)
    options = {"num_beams": 6 if retry else 4, "num_return_sequences": 3 if retry else 1,
               "early_stopping": True, "no_repeat_ngram_size": 3, "max_new_tokens": maximum}
    if not retry:
        options["repetition_penalty"] = 1.15
    with torch.inference_mode():
        tokens = model.generate(**inputs, **options)
    eos = tokenizer.eos_token_id
    return [text if completed_sequence(token_ids, eos, maximum) else "" for token_ids, text in zip(
        tokens.tolist(), tokenizer.batch_decode(tokens, skip_special_tokens=True), strict=True,
    )]


def generation_limit(longest, retry):
    return min(896, max(48, int(longest * (2.5 if retry else 2.2)) + 30))


def completed_sequence(token_ids, eos, maximum):
    return eos in token_ids and token_ids.index(eos) < maximum - 2


def uppercase_heading(text):
    words = reference_pattern.sub(" ", text).split()
    return bool(words) and len(words) <= 8 and " ".join(words).isupper()


def model_prose(source):
    if uppercase_heading(source):
        first = True

        def sentence_case(part):
            nonlocal first
            if first and any(char.isalpha() for char in part):
                first = False
                return re.sub(r"[^\W\d_]", lambda item: item[0].upper(), part.lower(), count=1)
            return part.lower()

        source = map_prose(source, sentence_case)
    return map_prose(source, lambda text: expand_acronym_context(expand_technical_shorthand(text)),
                     pattern=literal_fields)


def finish_translation(source, result):
    if "№" in reference_pattern.sub(lambda match: canonical_reference(match[0]), source):
        result = map_prose(result, lambda text: re.sub(r"\bN\s*(?=\d)", "№ ", text))
    result = map_prose(normalize_kazakh(result.strip()), acronym_case, pattern=literal_fields)
    result = normalize_bureaucratic_terms(source, result)
    if uppercase_heading(source):
        return map_prose(result, str.upper)
    # Only recover initial capitalization where the source used it.
    if result and source[:1].isupper() and re.match(r"[а-яёәғқңөұүһі]", result):
        result = result[0].upper() + result[1:]
    return result


def retry_candidates(torch, tokenizer, model, flagged, translations, invalid):
    for broad_mask in (False, True):
        if not flagged:
            return
        prepared = [mask_long_identifiers(map_prose(model_prose(source), clarify_ambiguous_terms, pattern=literal_fields),
                                          all_fields=broad_mask)
                    for source in flagged]
        candidates = generate_candidates(torch, tokenizer, model, [text for text, _ in prepared], retry=True)
        unresolved = []
        for index, (source, (_, slots)) in enumerate(zip(flagged, prepared, strict=True)):
            for candidate in candidates[index * 3:index * 3 + 3]:
                result = finish_translation(source, restore_identifiers(candidate, slots))
                result = preserve_inclusive_end_date(source, result)
                if (result.strip() and protected_fields(source) == protected_fields(result)
                        and not quality_issues(source, result)):
                    translations[source] = result
                    invalid.discard(source)
                    break
            else:
                if not broad_mask and (source in invalid or protected_fields(source) != protected_fields(translations[source])):
                    unresolved.append(source)
        flagged = unresolved
