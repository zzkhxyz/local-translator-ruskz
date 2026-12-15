from collections import Counter
from functools import lru_cache
import json
import os
from pathlib import Path
import re

from fastapi import HTTPException

model_path = Path(os.environ.get("TRANSLATOR_MODEL", Path(__file__).with_name("model")))
number_pattern = re.compile(
    r"(?<!\d)[+−-]?(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d+)?"
    r"|\d+(?:[./:,]\d+)*)"
)
reference_pattern = re.compile(
    r"https?://[^\s<>«»()]+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}"
    r"|(?<![\w-])(?=[A-Z\d-]*[A-Z])(?=[A-Z\d-]*\d)[A-Z\d]+(?:-[A-Z\d]+)*(?!\w)"
)
iban_pattern = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}(?!\w)")
inclusive_range = re.compile(
    r"\bне ранее (\d{2}\.\d{2}\.\d{4}) и не позднее (\d{2}\.\d{2}\.\d{4})", re.IGNORECASE
)
sentence_boundary = re.compile(r"(?<=[.!?…])\s+(?=[А-ЯЁA-Z«])")
mixed_word = re.compile(r"\b[А-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІіIi]+\b")
legal_terms = (
    (r"\bзадолженност\w*", r"берешек|берешег|қарыз|борыш"),
    (r"\bсудебн\w+\s+расход\w*", r"сот\w*\s+шығы[нс]"),
    (r"\bсанкци\w*", r"санкци\w*"),
    (r"\bнеустойк\w*", r"тұрақсыздық\s+айыб|өсімпұл|айыпақы"),
    (r"\bпросто[йяею]\b", r"тоқта(?:п|у|ған|са)|тұрып қал|іркіліс|жұмыс\w*\s+істеме|жұмыс\w*\s+үзіліс"),
    (r"\bне вправе\b", r"құқылы\s+емес|қақысы\s+жоқ|құқы\w*\s+жоқ"),
    (r"\bне освобождает\b", r"босатпай"),
    (r"\bне означает\b", r"білдірмей|дегенді\s+білдірмей"),
    (r"\bне позднее\b", r"кешіктір|кеш\s+емес|дейін|кешігуге\s+болмай"),
    (r"\bне ранее\b", r"ерте|бұрын\s+емес"),
    (r"\bне рассматривается\b", r"қаралмай|қарауға\s+жатпай"),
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


def normalize_kazakh(text):
    parts = []
    offset = 0
    for match in reference_pattern.finditer(text):
        parts.extend((_normalize_prose(text[offset:match.start()]), match[0]))
        offset = match.end()
    parts.append(_normalize_prose(text[offset:]))
    return "".join(parts)


def _normalize_prose(text):
    text = mixed_word.sub(
        lambda match: match[0].translate(str.maketrans("iI", "іІ"))
        if re.search(r"[А-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі]", match[0]) else match[0], text,
    )
    text = re.sub(r"\b(?:No|Nº|N°)\s*(?=\d)", "№ ", text)
    return re.sub(r"(?<=[А-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі])\.(?=\d{2}\.\d{2}\.\d{4})", ". ", text)


@lru_cache(maxsize=1)
def load_engine():
    if not (model_path / "model.safetensors").is_file():
        raise HTTPException(503, "Файлы модели не найдены.")
    import torch
    from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

    torch.set_num_threads(2)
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
    return torch, tokenizer, model.eval()


def numeric_fields(text):
    return Counter(
        re.sub(r"\s", "", value).replace("−", "-").replace(",", ".")
        for value in number_pattern.findall(text)
    )


def protected_fields(text):
    references = [match[0].rstrip(".,;:!?") for match in reference_pattern.finditer(text)]
    return numeric_fields(reference_pattern.sub(" ", text)) + Counter(references)


def missing_legal_terms(source, translation):
    missing = [match.group() for pattern, equivalent in legal_terms
               if (match := re.search(pattern, source, re.IGNORECASE))
               and not re.search(equivalent, translation, re.IGNORECASE)]
    if re.search(r"\bштрафн\w+\s+санкци\w*", source, re.IGNORECASE) and re.search(r"\bайыппұл", translation, re.IGNORECASE):
        missing = [term for term in missing if not term.casefold().startswith("санкци")]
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
        if (not re.search(r"әр\s*күн|әрбір\s+(?:күнтізбелік\s+)?күн|күн\s+сайын", translation, re.IGNORECASE)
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
    subjects = {"серверов": "серверы не работают", "оборудования": "оборудование не работает",
                "насосов": "насосы не работают",
                "системы": "система не работает"}
    text = re.sub(r"\bпри простое\s+(серверов|оборудования|насосов|системы)\b",
                  lambda match: "если " + subjects[match[1].lower()], text, flags=re.IGNORECASE)
    text = re.sub(r"\bпри простое\b", "при остановке работы", text, flags=re.IGNORECASE)
    text = re.sub(r"\bне перечисляйте\b", "не переводите", text, flags=re.IGNORECASE)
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


def mask_long_identifiers(text):
    slots = {}

    def replace(match):
        number = 731 + len(slots)
        while str(number) in text or str(number) in slots:
            number += 1
        slots[str(number)] = match[0]
        return str(number)

    return iban_pattern.sub(replace, text), slots


def restore_identifiers(text, slots):
    for slot, original in slots.items():
        text, count = re.subn(rf"(?<!\w){slot}(?!\w)", lambda _: original, text)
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
        r"(\d+(?:[,.]\d+)?)\s*%\s*(суммы|цены)\s+за день(\.?)", text, re.IGNORECASE,
    )
    if penalty:
        context = {"при просрочке оплаты": "Төлем мерзімі өткен жағдайда",
                   "при просрочке поставки": "Жеткізу мерзімі өткен жағдайда",
                   "за просрочку": "Мерзім өткен жағдайда"}[penalty[1].lower()]
        party = {"исполнитель": "Орындаушы", "подрядчик": "Мердігер", "поставщик": "Өнім беруші",
                 "покупатель": "Сатып алушы", "заказчик": "Тапсырыс беруші"}[penalty[2].lower()]
        amount = {"суммы": "соманың", "цены": "бағаның"}[penalty[4].lower()]
        return f"{context} {party} әрбір кешіккен күн үшін {amount} {penalty[3]} %-ын төлейді{penalty[5]}"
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


def split_long_paragraph(text, tokenizer):
    text = text.strip()
    if len(tokenizer.encode(text, verbose=False)) <= 384:
        return [text]
    parts = []
    for sentence in sentence_boundary.split(text):
        if len(tokenizer.encode(sentence, verbose=False)) <= 384:
            parts.append(sentence)
            continue
        words = sentence.split()
        chunk = []
        for word in words:
            if len(tokenizer.encode(" ".join([*chunk, word]), verbose=False)) > 384:
                if not chunk or len(tokenizer.encode(word, verbose=False)) > 384:
                    raise HTTPException(422, "В документе есть слишком длинная последовательность без пробелов.")
                parts.append(" ".join(chunk))
                chunk = []
            chunk.append(word)
        if chunk:
            parts.append(" ".join(chunk))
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
    pending = [text for text in unique if text.strip() not in approved and re.search(r"[А-Яа-яЁё]", text)]
    if not pending:
        return [approved.get(text.strip(), text) for text in paragraphs]
    torch, tokenizer, model = load_engine()
    pieces_by_paragraph = {
        text: [piece for sentence in (sentence_boundary.split(text) if sentencewise else [text])
               for piece in split_long_paragraph(sentence, tokenizer)]
        for text in pending
    }
    # Batch similar lengths to limit decoder padding, then reconstruct original order.
    pieces = list(dict.fromkeys(piece for group in pieces_by_paragraph.values() for piece in group))
    if sentencewise:
        translations.update((piece, fixed) for piece in pieces
                            if (fixed := fixed_payment_instruction(piece) or fixed_attachment_instruction(piece)) is not None)
        pieces = [piece for piece in pieces if piece not in translations]
    pieces.sort(key=len)
    for offset in range(0, len(pieces), 4):
        batch = pieces[offset:offset + 4]
        inputs = tokenizer(batch, padding=True, return_tensors="pt", verbose=False)
        with torch.inference_mode():
            tokens = model.generate(**inputs, num_beams=2, max_new_tokens=512)
        if tokens.shape[1] >= 513:
            raise HTTPException(422, "Один фрагмент перевода слишком длинный. Разбейте исходный абзац.")
        decoded = tokenizer.batch_decode(tokens, skip_special_tokens=True)
        for source, result in zip(batch, decoded, strict=True):
            if not result.strip():
                raise HTTPException(422, "Модель вернула пустой перевод одного из фрагментов.")
            translations[source] = normalize_kazakh(result)
        if sentencewise:
            flagged = [source for source in batch if
                       protected_fields(source) != protected_fields(translations[source])
                       or missing_legal_terms(source, translations[source])]
            if flagged:
                retry_sources = [mask_long_identifiers(clarify_ambiguous_terms(source)) for source in flagged]
                retry_inputs = tokenizer(
                    [masked for masked, _ in retry_sources],
                    padding=True, return_tensors="pt", verbose=False,
                )
                with torch.inference_mode():
                    retry_tokens = model.generate(
                        **retry_inputs, num_beams=6, num_return_sequences=3, max_new_tokens=512,
                    )
                decoded_retry = tokenizer.batch_decode(retry_tokens, skip_special_tokens=True)
                for index, source in enumerate(flagged):
                    for candidate_number in range(index * 3, index * 3 + 3):
                        if (retry_tokens[candidate_number] != tokenizer.pad_token_id).sum().item() >= 512:
                            continue
                        result = normalize_kazakh(restore_identifiers(
                            decoded_retry[candidate_number], retry_sources[index][1],
                        ))
                        result = preserve_inclusive_end_date(source, result)
                        if (result.strip() and protected_fields(source) == protected_fields(result)
                                and not missing_legal_terms(source, result)):
                            translations[source] = result
                            break
        progress(min(offset + len(batch), len(pieces)), len(pieces))
    outputs = []
    for index, text in enumerate(paragraphs):
        pieces_for_text = pieces_by_paragraph.get(text)
        if pieces_for_text is None:
            outputs.append(approved.get(text.strip(), text))
            continue
        outputs.append(" ".join(translations[piece] for piece in pieces_for_text))
        if review is not None:
            fields_changed = any(
                protected_fields(piece) != protected_fields(translations[piece]) for piece in pieces_for_text
            )
            missing = list(dict.fromkeys(
                term for piece in pieces_for_text for term in missing_legal_terms(piece, translations[piece])
            ))
            if fields_changed or missing:
                review[index] = (fields_changed, missing)
    return outputs
