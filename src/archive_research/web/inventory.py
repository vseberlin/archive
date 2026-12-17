"""Formatting a physical TFA finding aid never creates a UID or a record link."""
import re


def photo_number(value):
    # Keep suffixes and foreign identifiers intact. An unqualified number is a lead.
    match = re.fullmatch(r'(?:TFA[- ]?)?([0-9]{2})[ \u00a0]?([0-9]{2})[ \u00a0]?([0-9]{3})', value, re.I)
    return ''.join(match.groups()) if match else ''
