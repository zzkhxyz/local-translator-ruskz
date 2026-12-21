import re

from technical_text import NUMBER_REFERENCE, company_name, literal_fields, localize_reference, map_unprotected, technical_fields

ROLE = {"заказчик": "Тапсырыс беруші", "исполнитель": "Орындаушы",
        "поставщик": "Өнім беруші", "покупатель": "Сатып алушы",
        "кредитор": "Кредитор", "должник": "Борышкер"}
LABELS = {"кому": "Кімге", "от": "Кімнен", "иин/бин": "ЖСН/БСН", "адрес": "Мекенжайы",
          "бин": "БСН", "иин": "ЖСН", "тел": "Тел.", "тел.": "Тел."}
STYLE_WORDS = {**ROLE, **{f"{key}:": f"{value}:" for key, value in LABELS.items()}}
TABLE_LABELS = {"ПОКАЗАТЕЛЬ": "Көрсеткіш", "ЗНАЧЕНИЕ": "Мәні", "ЕДИНИЦА": "Бірлік"}
MONTHS = dict(zip(
    ("январь", "февраль", "март", "апрель", "май", "июнь",
     "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"),
    ("қаңтар", "ақпан", "наурыз", "сәуір", "мамыр", "маусым",
     "шілде", "тамыз", "қыркүйек", "қазан", "қараша", "желтоқсан"),
    strict=True,
))


def fixed_legal_label(text):
    if re.fullmatch(r"договор о при[её]мке и расч[её]тах", text, re.IGNORECASE):
        label = "Қабылдау және есеп айырысу туралы шарт"
        return label.upper() if text.isupper() else label
    if copies := re.fullmatch(r"в\s+(\d+)\s+экз\.?", text, re.IGNORECASE):
        return f"{copies[1]} данада"
    if clause := re.fullmatch(r"(?:п\.|пункт)\s*(\d+(?:\.\d+)*)(\.?)", text, re.IGNORECASE):
        return f"{clause[1]}-тармақ{clause[2]}"
    if match := re.fullmatch(r"(покупатель|поставщик|заказчик|исполнитель|кредитор|должник)(:?)", text, re.IGNORECASE):
        result = ROLE[match[1].casefold()]
        return (result.upper() if match[1].isupper() else result) + match[2]
    if re.fullmatch(r"(?:№|No|Но|Nº|N°)\s*р\s*/\s*с", text, re.IGNORECASE):
        return "Р/с №"
    if re.fullmatch(r"(?:серийный|сериялық)\s*(?:№|No|Но|Nº|N°)", text, re.IGNORECASE):
        return "СЕРИЯЛЫҚ №" if text.isupper() else "Сериялық №"
    if match := re.fullmatch(rf"(Договор)(\s+)({NUMBER_REFERENCE})", text, re.IGNORECASE):
        heading = "ШАРТ" if match[1].isupper() else "Шарт"
        return heading + match[2] + localize_reference(match[3])
    if not re.search(r"[^\W\d_]", technical_fields.sub("", text)):
        return technical_fields.sub(lambda match: localize_reference(match[0]), text)
    return None


def waybill(source):
    return re.search(r"\bнакладн(?:ая|ую|ой|ые|ых|ыми|ым)\b(?!\s+(?:расход|затрат|плат|детал|элемент|замок|панел)\w*)",
                     source, re.IGNORECASE)


def normalize_bureaucratic_terms(source, translated):
    substitutions = []
    if re.search(r"\b(?:измен\w*|меня\w*)\b[^.!?;]{0,35}\bсостав\w*\s+работ\b", source, re.I):
        translated = map_unprotected(translated, literal_fields, lambda text: re.sub(
            r"(\bжұмыстардың\s+құрамын|\bжұмыс\s+құрамын)([^.!?;]{0,90}?)\bауыстыруға\b",
            r"\1\2өзгертуге", text, flags=re.I))
    if re.search(r"\b(?:направьте|отправьте|вышлите|перешлите)\b", source, re.I) and "@" in source:
        substitutions.append((r"\bжолдаңыз\b(?=[.!?]?$)", "жіберіңіз"))
    if re.search(r"\bне\s+более\b", source, re.I):
        translated = map_unprotected(translated, literal_fields, lambda text: re.sub(
            r"\b([Ққ]ұн)нан\s+(\d+(?:[.,]\d+)?)\s+пайыздан(?=\s+аспай)",
            r"\1ның \2 пайызынан", text))

    if waybill(source):
        substitutions.append((r"\bжөнелтпе\s+құжат", "жүкқұжат"))
    if re.search(r"\bзаказчик\w*", source, re.IGNORECASE):
        substitutions.append((r"\bтапсырысшы\b", "тапсырыс беруші"))
    if (re.search(r"\bответственност\w*", source, re.I)
            and re.search(r"\bсолидарн\w*", source, re.I)
            and not re.search(r"\bобщая\s+ответственность\b", source, re.I)):
        substitutions.append((r"\bортақ(?=\s+жауапкершілік)", "ортақтасқан"))
    if re.search(r"\bисполнительн\w+\s+документ\w*", source, re.I):
        substitutions.append((r"\bатқару(?=\s+құжат)", "атқарушылық"))
    if re.search(r"\bрассмотреть\s+ходатайство\s+по\s+существу\b", source, re.I):
        substitutions.append((r"\bөтінішті(?=\s+мәні\s+бойынша\s+қара)", "өтінішхатты"))
        if re.search(r"\bотзыва\s+основного\s+заявления\b", source, re.I):
            substitutions.append((r"\bнегізгі\s+мәлімдемені(?=\s+қайтарып)", "негізгі өтінішті"))
    if re.search(r"\bтенге\b", source, re.I):
        substitutions.append((r"\bтеңгедан\b", "теңгеден"))
        if re.search(r"\bпревышает\s+\d[\d \u00a0\u202f.,]*\s+тенге\b", source, re.I):
            substitutions.append((r"\bтеңгеге(?=\s+ас(?:па|ады|қан|атын|ып|са))", "теңгеден"))
    for pattern, replacement in substitutions:
        def apply(prose):
            def substitute(match):
                if match[0].isupper():
                    return replacement.upper()
                return replacement.capitalize() if match[0][0].isupper() else replacement
            return re.sub(pattern, substitute, prose, flags=re.IGNORECASE)
        translated = map_unprotected(translated, literal_fields, apply)

    if (re.search(r"\bпоставщик\w*", source, re.IGNORECASE)
            and not re.search(r"\b(?:перевозчик|экспедитор|доставщик)\w*", source, re.IGNORECASE)):
        translated = map_unprotected(
            translated, literal_fields,
            lambda prose: re.sub(
                r"\b[Жж]еткізуші",
                lambda match: ROLE["поставщик"] if match[0][0].isupper() else ROLE["поставщик"].lower(),
                prose,
            ),
        )
    if re.search(rf"\bв\s+деле\s+{NUMBER_REFERENCE}", source, re.IGNORECASE):
        translated = map_unprotected(
            translated, literal_fields,
            lambda prose: re.sub(rf"({NUMBER_REFERENCE})\s+істе\b", r"\1 ісінде", prose),
        )
    if (re.search(r"\bзаявител\w*", source, re.IGNORECASE)
            and not re.search(r"\b(?:истец|истц\w+|жалобщик\w*)\b", source, re.IGNORECASE)):
        translated = map_unprotected(
            translated, literal_fields,
            lambda prose: re.sub(
                r"\b[Аа]рыз беруші",
                lambda match: "Өтініш беруші" if match[0][0].isupper() else "өтініш беруші",
                prose,
            ),
        )
    if re.search(r"\bпереносит\s+рассмотрение\b", source, re.IGNORECASE):
        translated = map_unprotected(
            translated, literal_fields,
            lambda prose: re.sub(r"(\bқарауды\b[^.!?;]{0,90})\bауыстырады\b", r"\1кейінге қалдырады", prose),
        )
    if re.search(r"\bнерабочих\s+праздничных\s+дней\b", source, re.IGNORECASE):
        translated = map_unprotected(
            translated, literal_fields,
            lambda prose: prose.replace("жұмыс істемейтін мереке күндері",
                                        "жұмыс күніне жатпайтын мереке күндері"),
        )
    return translated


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
    def apply_rules(prose):
        defined_terms = {**ROLE, "договор": "Шарт", "соглашение": "Келісім"}
        for match in re.finditer(r"\(далее\s*[-–—]\s*([А-Яа-яЁё]+)\)", source, re.IGNORECASE):
            if term := defined_terms.get(match[1].casefold()):
                prose = re.sub(
                    rf"\([^()\n]{{0,26}}?[-–—]\s*{re.escape(term)}\)",
                    f"(бұдан әрі — {term})", prose, count=1, flags=re.IGNORECASE,
                )
        if re.search(r"\bзакрывающ\w+\s+документ\w*", source, re.IGNORECASE):
            prose = re.sub(r"\bжабатын(?=\s+құжат)", "есеп айырысу", prose, flags=re.IGNORECASE)
        if " — " in source:
            prose = re.sub(r"\s+[-–]\s+", " — ", prose)
        if " / " in source:
            prose = re.sub(r"(?<=\w)\s*/\s*(?=\w)", " / ", prose)
        if "№" in source:
            prose = re.sub(r"\b(?:N|No|Nº|N°)\s*(?=\d)", "№ ", prose)
        return prose

    translated = map_unprotected(translated, literal_fields, apply_rules)
    attachment = re.search(r"на\s+(\d+)\s*л\.\s*в\s+(\d+)\s*экз\.\s*$", source, re.IGNORECASE)
    if attachment:
        translated = re.sub(
            r"(?:—|[-–])?\s*(?:на\s+)?\d+\s*(?:л\.?|п\.?|парақ\w*)"
            r"\s*(?:в\s+)?\d+\s*(?:экз\.?|дана\w*)\.?\s*$",
            f"— {attachment[1]} п., {attachment[2]} данада.", translated,
        )
    return translated
