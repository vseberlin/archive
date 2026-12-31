"""Years that a German passage states, told apart from quantities and numbers.

German nouns are capitalised. A number in front of one is read as a quantity,
as in "1500 Geräte", unless a date word introduces it, as in "im Mai 1961".
Unclear cases do not count as a date. Text without capitals needs a date word.
"""
import re


YEAR = r'(?:1[89]|20)\d\d'
DASH = r'\u00ad\u2010-\u2015\u2212\-'
_MONTHS = (r'(?:Januar|Februar|März|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember|'
           r'(?:Jan|Febr?|Apr|Aug|Sept?|Okt|Nov|Dez)\b\.?)')
_CUE = re.compile(r'(?:(?<!\bpro )(?<!\bje )(?<!\bjedes )\b\w*jahr(?:e|es)?|\bseit|\b' + _MONTHS +
                  r'|\b(?:Sommer|Herbst|Winter|Quartal)|\b\d{1,2}\.\s?\d{1,2}\.)\s*\Z', re.I)
_NOT_A_YEAR = re.compile(r'\b(?:Raum|Zimmer|Zeichnung|Blatt|Seite|Plan|Typ|Modell|Inventar|insgesamt|etwa|'
                         r'rund|ca\.|zirka|knapp|fast|nur|über|jährlich)\s*\Z', re.I)
_QUANTITY = re.compile(r'\s*%|\s+(?:kg|g|t|km|m|cm|mm|qm|m²|m³|l|h|kWh|Std|Stck|Stk)\b|'
                       r'(?:\s+(?:neue|alte|weitere|fertige|große|kleine|defekte|verschiedene|ge\w+te)[nr]?'
                       r'(?:\s+und\s+\w+te[nr]?)?)?\s+["„»]?[A-ZÄÖÜ]|\s+["„»]')
_NUMBERED = re.compile(r'\b(?:Kostenstellen?|Kst\.?|Durchwahl|Gebäude|Geb\.|Bau|Telefon|Tel\.?|Nr\.?|Nummer)'
                       r'\s*:?\s*\d{4}\b', re.I)
_SPAN = re.compile(rf'\b{YEAR}\s*(?:[{DASH}/]|bis\b)\s*\d+', re.I)
_STATED = re.compile(rf'(?<![\w/{DASH}])(?:(?:0?[1-9]|1[0-2])/)?({YEAR})(?!\w|[.,]\d)')
# Periods inside a date or its abbreviation do not end a sentence.
_DATE_DOT = re.compile(rf'\b(?:\d{{1,2}}\.(?=\s?(?:{_MONTHS}|\d{{1,2}}\.\s?{YEAR}|{YEAR}))|[IVX]+\.(?=\s?Quartal)|'
                       rf'(?:Jan|Febr?|Apr|Aug|Sept?|Okt|Nov|Dez|gegr|erb|ca)\.(?=\s?{YEAR}))', re.I)


def keep_together(text):
    """Mask periods inside dates. The length and every offset stay the same."""
    return _DATE_DOT.sub(lambda m: m[0][:-1] + ' ', text)


def stated(passage, identifier):
    """Return the stated years, or None if a span leaves the year open."""
    prose = passage != passage.lower()
    text = _NUMBERED.sub(' ', identifier.sub(' ', passage))
    for match in _SPAN.finditer(text):
        if not _QUANTITY.match(text, match.end()):
            return None
    years = set()
    for match in _STATED.finditer(text):
        before = text[:match.start(1)]
        if _CUE.search(before) or (prose and not _NOT_A_YEAR.search(before)
                                   and not _QUANTITY.match(text, match.end())):
            years.add(int(match[1]))
    return years
