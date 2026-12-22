"""Formatting a physical TFA finding aid never creates a UID or a record link."""
import re


def photo_number(value):
    # Keep suffixes and foreign identifiers intact. An unqualified number is a lead.
    match = re.fullmatch(r'(?:TFA[- ]?)?([0-9]{2})[ \u00a0]?([0-9]{2})[ \u00a0]?([0-9]{3})', value, re.I)
    return ''.join(match.groups()) if match else ''


def inventory_term(value):
    """Normalize search spellings, retaining complete numeric suffixes."""
    if number := photo_number(value):
        return 'TFA-' + number
    match = re.fullmatch(r'TFA[- ]?([0-9]{2,7}(?:-[0-9]+)*)|([0-9]{5,7}(?:-[0-9]+)*)',
                         value, re.I)
    if match:
        return 'TFA-' + (match[1] or match[2])
    return ''


def inventory_pattern(value, *, postgres=False):
    """Match complete inventory mentions, with an explicit suffix when given."""
    term = inventory_term(value)
    if not re.fullmatch(r'TFA-[0-9]{6,7}(?:-[0-9]+)*', term):
        return ''
    digits, *suffix = term[4:].split('-')
    # PostgreSQL's space class can omit the nonbreaking spaces in older inventories.
    gap = '[[:space:]\u00a0]*' if postgres else r'\s*'
    left, right = (r'\m', r'\M') if postgres else (r'(?<!\w)', r'(?!\w)')
    number = digits if len(digits) == 6 else gap.join((digits[:2], digits[2:4], digits[4:]))
    tail = ''.join('-' + part for part in suffix)
    return left + '(?<!-)(?:TFA-?' + gap + ')?' + number + tail + right + '(?!-[0-9])'
