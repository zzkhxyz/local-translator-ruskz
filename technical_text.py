import json
from pathlib import Path
import re


PHONE_EXTENSION = r"\+\d[\d \u00a0()\-]{6,}\d[ \t]*[,;]?[ \t]*(?:доб\.|қос\.)[ \t]*\d{2,8}"
TECHNICAL_FIELDS = (
    rf"{PHONE_EXTENSION}"
    r"|(?<!\w)\d+(?:[.,]\d+)?[ \u00a0]*×[ \u00a0]*(?:\d+(?:[.,]\d+)?|[A-Za-z][A-Za-z0-9-]*)"
    r"|(?<!\w)[A-Za-z][A-Za-z0-9]*[ \u00a0]*(?:≤|≥|±|<|>)[ \u00a0]*\d+(?:[.,]\d+)?"
    r"|№[ \u00a0]*\d+(?:[/-][0-9A-ZА-ЯЁ]+)*"
    r"|(?<![\w-])PostgreSQL(?:-[A-Z0-9]+)*(?!\w)"
    r"|(?<!\w)[А-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі]+-[A-Z]{2,}[A-Z0-9-]*(?!\w)"
    r"|(?<!\w)(?:[A-Z]{2,}[A-Z0-9]*(?:-[A-Z0-9]+)*|ПСИ|СКЗИ)(?!\w)"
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


def split_numbered_line(text):
    match = numbered_line.fullmatch(text)
    return (text[:match.start(1)], match[1]) if match else ("", text)


def protect_abbreviation_dots(text):
    return technical_abbreviation.sub(lambda match: match[1] + "\ue000", text)


def fixed_technical_label(text, *, row_context=""):
    label = _glossary["labels"].get(text.casefold())
    if label:
        return label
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
}
_carrier_pattern = re.compile(
    r"\b(VPN\s+(?=желі)|PostgreSQL\s+(?=жүйе))("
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
    for acronym in ("PostgreSQL", "VPN"):
        if (re.match(rf"^[Вв]\s+{acronym}(?![\w-])", source)
                and re.search(rf"\b{acronym}\s+жыл\w*", result)):
            missing.append(f"уточнить связь с {acronym}")
    return missing
