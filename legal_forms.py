import re


OPF = {"ТОО": "ЖШС", "АО": "АҚ", "ИП": "ЖК"}
ROLE = {"заказчик": "Тапсырыс беруші", "исполнитель": "Орындаушы",
        "поставщик": "Өнім беруші", "покупатель": "Сатып алушы",
        "кредитор": "Кредитор", "должник": "Борышкер"}
LABELS = {"кому": "Кімге", "от": "Кімнен", "иин/бин": "ЖСН/БСН", "адрес": "Мекенжайы",
          "бин": "БСН", "иин": "ЖСН", "тел": "Тел.", "тел.": "Тел."}
STYLE_WORDS = {**ROLE, **{f"{key}:": f"{value}:" for key, value in LABELS.items()}}
MONTHS = dict(zip(
    ("январь", "февраль", "март", "апрель", "май", "июнь",
     "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"),
    ("қаңтар", "ақпан", "наурыз", "сәуір", "мамыр", "маусым",
     "шілде", "тамыз", "қыркүйек", "қазан", "қараша", "желтоқсан"),
    strict=True,
))


def company_name(value):
    return re.sub(r"\b(ТОО|АО|ИП)\s+(«[^»]+»)", lambda m: f"{m[2]} {OPF[m[1]]}", value)


def localize_address(value):
    known = {
        "район есиль": "Есіл ауданы",
        "пр. мангилик ел": "Мәңгілік Ел даңғ.",
        "ул. кунаева": "Қонаев көш.",
    }
    parts = []
    for part in value.split(","):
        part = part.strip()
        if part.casefold() in known:
            part = known[part.casefold()]
        elif match := re.fullmatch(r"г\.?\s+(.+)", part, re.IGNORECASE):
            part = match[1] + " қ."
        elif match := re.fullmatch(r"(?:д\.?|кв\.?|офис)\s+([\d/]+[А-Яа-я]?)", part, re.IGNORECASE):
            kind = part.split()[0].rstrip(".").casefold()
            part = f"{match[1]}-{ {'д': 'үй', 'кв': 'пәтер', 'офис': 'кеңсе'}[kind]}"
        parts.append(part)
    return ", ".join(parts)


def request_header(text):
    match = re.fullmatch(
        r"(?:На основании изложенного\s+)?просим\s+(Исполнителя|Заказчика|Поставщика|Покупателя)"
        r"\s+(?:в срок\s+)?до\s+(\d{2}\.\d{2}\.\d{4})(?:\s*г\.)?:", text, re.IGNORECASE,
    )
    if not match:
        return None
    roles = {"исполнителя": "Орындаушыдан", "заказчика": "Тапсырыс берушіден",
             "поставщика": "Өнім берушіден", "покупателя": "Сатып алушыдан"}
    lead = "Осыған орай " if text.lower().startswith("на основании") else ""
    role = roles[match[1].casefold()]
    return f"{lead}{role} {match[2]} ж. дейін мыналарды сұраймыз:"


def request_item(text):
    match = re.fullmatch(r"Предоставить оригиналы закрывающих документов\s*\(([^)]+)\)\.?", text, re.IGNORECASE)
    if match:
        fields = re.sub(r"\bЭСФ\b", "ЭШФ", match[1])
        fields = re.sub(r"\bи\b", "және", fields)
        return f"Есеп айырысу құжаттарының ({fields}) түпнұсқаларын ұсынуды."
    if re.fullmatch(r"Подписать и направить в адрес Заказчика два экземпляра Акта сверки взаимных расч[её]тов\.?",
                    text, re.IGNORECASE):
        return "Өзара есеп айырысуды салыстыру актісінің екі данасына қол қоюды және оларды Тапсырыс берушіге жіберуді."
    if re.fullmatch(r"Подтвердить отсутствие материальных претензий к Заказчику\.?", text, re.IGNORECASE):
        return "Тапсырыс берушіге материалдық талабы жоқ екенін растауды."
    return None


def preserve_typography(source, translated):
    defined_terms = {**ROLE, "договор": "Шарт", "соглашение": "Келісім"}
    for match in re.finditer(r"\(далее\s*[-–—]\s*([А-Яа-яЁё]+)\)", source, re.IGNORECASE):
        if term := defined_terms.get(match[1].casefold()):
            translated = re.sub(
                rf"\([^()\n]{{0,26}}?[-–—]\s*{re.escape(term)}\)",
                f"(бұдан әрі — {term})", translated, count=1, flags=re.IGNORECASE,
            )
    if re.search(r"\bзакрывающ\w+\s+документ\w*", source, re.IGNORECASE):
        translated = re.sub(r"\bжабатын(?=\s+құжат)", "есеп айырысу", translated, flags=re.IGNORECASE)
    if " — " in source:
        translated = re.sub(r"\s+[-–]\s+", " — ", translated)
    if " / " in source:
        translated = re.sub(r"(?<=\w)\s*/\s*(?=\w)", " / ", translated)
    if "№" in source:
        translated = re.sub(r"\b(?:N|No|Nº|N°)\s*(?=\d)", "№ ", translated)
    attachment = re.search(r"на\s+(\d+)\s*л\.\s*в\s+(\d+)\s*экз\.\s*$", source, re.IGNORECASE)
    if attachment:
        translated = re.sub(
            r"(?:—|[-–])?\s*(?:на\s+)?\d+\s*(?:л\.?|п\.?|парақ\w*)"
            r"\s*(?:в\s+)?\d+\s*(?:экз\.?|дана\w*)\.?\s*$",
            f"— {attachment[1]} п., {attachment[2]} данада.", translated,
        )
    return translated
