import json
from pathlib import Path
import re


PHONE_EXTENSION = r"\+\d[\d \u00a0()\-]{6,}\d[ \t]*[,;]?[ \t]*(?:доб\.|қос\.)[ \t]*\d{2,8}"
MATH = r"\\\([^\r\n]*?\\\)|\\\[[^\r\n]*?\\\]|(?<![\\$])\$\$[^$\r\n]+?\$\$(?!\$)|(?<![\\$])\$[^$\r\n]+?\$(?![$\d])"
OPF = {"ТОО": "ЖШС", "АО": "АҚ", "ИП": "ЖК"}
_company_kind = r"(?:ТОО|АО|ИП|ООО|ЖШС|АҚ|ЖК)"
_company_quote = r'(?:«[^»\r\n]+»|"[^"\r\n]+")'
COMPANY = rf"(?:(?<!\w){_company_kind}[ \u00a0]+{_company_quote}|{_company_quote}[ \u00a0]+{_company_kind}(?!\w))"
NUMBER_REFERENCE = (r"(?:№|(?<!\w)(?i:No|Nº|N°))[ \u00a0]*"
                    r"(?:\d+(?:[./-][0-9A-ZА-ЯЁ]+)*|[A-ZА-ЯЁ]+[-/]\d[\dA-ZА-ЯЁ]*(?:[./-][\dA-ZА-ЯЁ]+)*)(?!\w)")
SIGNATURE = r"[_\.]{4,}|(?<!\w)М\.[ПО]\.(?!\w)"
literal_fields = re.compile(rf"{MATH}|{COMPANY}|{SIGNATURE}")
_math = re.compile(MATH)
_company = re.compile(COMPANY)
_number_reference = re.compile(NUMBER_REFERENCE)
_stamp = re.compile(r"(?<!\w)М\.[ПО]\.(?!\w)")
TECHNICAL_FIELDS = (
    rf"{MATH}|{COMPANY}|{SIGNATURE}|{NUMBER_REFERENCE}|{PHONE_EXTENSION}"
    r"|(?<!\w)\d+(?:[.,]\d+)?[ \u00a0]*×[ \u00a0]*(?:\d+(?:[.,]\d+)?|[A-Za-z][A-Za-z0-9-]*)"
    r"|(?<!\w)[A-Za-z][A-Za-z0-9]*[ \u00a0]*(?:≤|≥|±|<|>)[ \u00a0]*\d+(?:[.,]\d+)?"
    r"|(?<!\w)[A-ZА-ЯЁ]{2,}\d+(?:\.\d+)+(?![\w]|\.\d)"
    r"|(?<!\w)1[CС]:ERP(?!\w)"
    r"|(?<![\w-])PostgreSQL(?:-[A-Z0-9]+)*(?!\w)"
    r"|(?<!\w)[А-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі]+-[A-Z]{2,}[A-Z0-9-]*(?!\w)"
    r"|(?<!\w)(?:[A-Z]{2,}[A-Z0-9]*(?:-[A-Z0-9]+)*|ПСИ|СКЗИ|СМГС)(?!\w)"
)
technical_fields = re.compile(TECHNICAL_FIELDS)
phone_extension = re.compile(PHONE_EXTENSION)
technical_abbreviation = re.compile(
    r"\b(доб|исп|ст|лиц)\.(?=[ \t\u00a0]*(?:\d|[А-ЯЁA-Z]))"
)
numbered_line = re.compile(
    r"^[ \t]*(?:(?:\d+[.)]|\d{1,2}(?:\.\d{1,2})+[.)]?)[ \t]+"
    r"|\d{1,3}[ \t]+(?=[А-ЯЁ«]))(\S.*)$", re.DOTALL,
)

_glossary = json.loads(Path(__file__).with_name("technical-glossary.json").read_text(encoding="utf-8"))
NAMED_ACRONYMS = frozenset(_glossary["acronym_cases"])
_term_checks = [
    (re.compile(row["source"], re.IGNORECASE), re.compile(row["target"], re.IGNORECASE))
    for row in _glossary["checks"]
]


def map_unprotected(text, pattern, transform, references=lambda value: value):
    parts = []
    offset = 0
    for match in pattern.finditer(text):
        parts.extend((transform(text[offset:match.start()]), references(match[0])))
        offset = match.end()
    parts.append(transform(text[offset:]))
    return "".join(parts)


def split_numbered_line(text):
    match = numbered_line.fullmatch(text)
    return (text[:match.start(1)], match[1]) if match else ("", text)


def protect_abbreviation_dots(text):
    text = technical_fields.sub(lambda match: match[0].translate(str.maketrans(".!?", "\ue000\ue001\ue002")), text)
    return technical_abbreviation.sub(lambda match: match[1] + "\ue000", text)


def company_name(text):
    def localize(match):
        value = match[0]
        kind, _, name = value.partition(" ")
        if kind not in OPF and "\u00a0" in value:
            kind, _, name = value.partition("\u00a0")
        if kind in OPF:
            return f"{name.lstrip()} {OPF[kind]}"
        return value

    return _company.sub(localize, text)


def canonical_reference(value):
    if _number_reference.fullmatch(value):
        return "№" + re.sub(r"^(?:№|(?i:No|Nº|N°))\s*", "", value)
    if _stamp.fullmatch(value):
        return "М.О."
    if _company.fullmatch(value):
        return company_name(value)
    if _math.fullmatch(value) or re.fullmatch(SIGNATURE, value):
        return value
    value = value.rstrip(".,;:!?")
    if phone_extension.fullmatch(value):
        value = value.replace("қос.", "доб.")
    return re.sub(r"\s+", "", value)


def localize_reference(value):
    if _number_reference.fullmatch(value) and not value.startswith("№"):
        return "№ " + canonical_reference(value)[1:]
    if _stamp.fullmatch(value):
        return "М.О."
    return company_name(value) if _company.fullmatch(value) else value


def fixed_technical_label(text, *, row_context=""):
    label = _glossary["labels"].get(text.casefold())
    if label:
        return label
    if re.fullmatch(r"шт\.?", text, re.IGNORECASE):
        return "ДАНА" if text.isupper() else "дана"
    if re.fullmatch(r"\(?исп\.[ \u00a0]+[A-ZА-ЯЁ]{2,}\d+(?:\.\d+)*\)?", text):
        return text
    if re.fullmatch(r"\d+\s*×\s*\d+(?:[.,]\d+)?\s*(?:Вт|кВт|В|А)", text):
        return text
    license_unit = re.fullmatch(r"(?:(\d+)\s+)?лиц\.", text, re.IGNORECASE)
    if license_unit:
        if re.search(r"\bлицензи\w*", row_context, re.IGNORECASE):
            return f"{license_unit[1]} лицензия" if license_unit[1] else "лицензия"
        return text
    contact = re.fullmatch(
        rf"Свяжитесь по телефону\s+({PHONE_EXTENSION}),\s*(e-?mail:\s*[\w.+-]+@[\w.-]+\.[A-Za-z]{{2,}})(\.?)",
        text, re.IGNORECASE,
    )
    if contact:
        phone = contact[1].replace("доб.", "қос.")
        return f"{phone} нөміріне хабарласыңыз, {contact[2]}{contact[3]}"
    compliance = re.fullmatch(
        r"Проверьте соответствие\s+(ISO(?:/IEC)?\s+\d+(?::\d+)?)\s+и работоспособность\s+"
        r"([^\W\d_]+-[A-Z]{2,}[A-Z0-9-]*)(\.?)", text,
    )
    if compliance:
        return (f"{compliance[1]} стандартына сәйкестікті және "
                f"{compliance[2]} жүйесінің жұмысқа жарамдылығын тексеріңіз{compliance[3]}")
    return None


def expand_technical_shorthand(text):
    text = re.sub(r"\bОЗУ\b", "оперативная память", text)
    text = re.sub(r"\bБП\b(?=.{0,25}(?:Вт|×))", "блок питания", text)
    return re.sub(r"\bлиц\.(?=\s+(?:на\s+)?(?:ПО\b|программ))", "лицензий", text, flags=re.IGNORECASE)


_acronym_context = re.compile(r"\b((?i:к|через|из|для|без|о))\s+(PostgreSQL|VPN)(?![\w-])")
_acronym_location = re.compile(
    r"^([Вв])\s+(VPN|PostgreSQL)(?=\s+(?:ограничьте|проверьте|настройте|измените|зафиксируйте)\b)"
)
_acronym_nouns = {
    "PostgreSQL": {"к": "системе", "через": "систему", "о": "системе", "genitive": "системы"},
    "VPN": {"к": "сети", "через": "сеть", "о": "сети", "genitive": "сети"},
}


def expand_acronym_context(text):
    # A nearby noun carries the case when the model sees a numeric identifier slot.
    text = re.sub(r"\b([Пп])о\s+СМГС\b",
                  lambda m: ("В" if m[1].isupper() else "в") + " соответствии с соглашением СМГС", text)
    text = _acronym_location.sub(lambda m: f"{m[1]} {_acronym_nouns[m[2]]['о']} {m[2]}", text)

    def replacement(match):
        preposition, acronym = match.groups()
        nouns = _acronym_nouns[acronym]
        noun = nouns.get(preposition.lower(), nouns["genitive"])
        return f"{preposition} {noun} {acronym}"

    return _acronym_context.sub(replacement, text)


def normalize_technical_terms(text):
    for rule in _glossary["context_rewrites"]:
        def replacement(match):
            return rule["forms"].get(match[1].casefold(), match[0])
        text = re.sub(rule["source"], replacement, text, flags=re.IGNORECASE)
    return text


_case_groups = (
    ("ға", "ге", "қа", "ке"), ("да", "де", "та", "те"),
    ("дан", "ден", "тан", "тен", "нан", "нен"),
    ("ның", "нің", "дың", "дің", "тың", "тің"), ("ны", "ні", "ды", "ді", "ты", "ті"),
)
_case_ending = re.compile(
    rf"\b({'|'.join(_glossary['acronym_cases'])})[-‑–]"
    rf"({'|'.join(ending for group in _case_groups for ending in group)})(?!\w)"
)
_carrier_endings = {
    "желіде": "желісінде", "желіге": "желісіне", "желіден": "желісінен",
    "желіні": "желісін", "желінің": "желісінің",
    "жүйеде": "жүйесінде", "жүйеге": "жүйесіне", "жүйеден": "жүйесінен",
    "жүйені": "жүйесін", "жүйенің": "жүйесінің",
    "келісімге": "келісіміне",
}
_carrier_pattern = re.compile(
    r"\b(VPN\s+(?=желі)|PostgreSQL\s+(?=жүйе)|СМГС\s+(?=келісім))("
    + "|".join(_carrier_endings) + r")\b"
)


def acronym_case(text):
    def replacement(match):
        name, ending = match.groups()
        index = next(index for index, forms in enumerate(_case_groups) if ending in forms)
        return name + _glossary["acronym_cases"][name][index]

    text = _case_ending.sub(replacement, text)
    return _carrier_pattern.sub(lambda match: match[1] + _carrier_endings[match[2]], text)


def technical_term_issues(source, result):
    missing = [match[0] for original, equivalent in _term_checks
               if (match := original.search(source)) and not equivalent.search(result)]
    if re.fullmatch(r"(?:\d+\s+)?лиц\.", source, re.IGNORECASE) and not re.search(r"лицензи", result, re.IGNORECASE):
        missing.append("уточнить сокращение «лиц.»")
    if (re.search(r"\b[Пп]о\s+СМГС\b", source)
            and not re.search(r"\bСМГС(?:[-‑](?:ке|ге))?\s+(?:келісім\w*\s+)?(?:сәйкес|бойынша)\b", result)):
        missing.append("уточнить связь с СМГС")
    for acronym in ("PostgreSQL", "VPN"):
        if (re.match(rf"^[Вв]\s+{acronym}(?![\w-])", source)
                and re.search(rf"\b{acronym}\s+жыл\w*", result)):
            missing.append(f"уточнить связь с {acronym}")
    return missing
