"""Read the evidence-backed terms in the recovered Industriesalon workbook bundle."""
import hashlib
import io
import json
import posixpath
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile


_MEMBERS = {
    '01-Thesaurus-Probe-Industriesalon.xlsx': (
        'Fotografie', 'Perspektive (Ansicht)', 'Darstellungstyp'),
    '04-Schlagworte_aus_FEB_008_Industriesalon.xlsx': ('Tabelle1',),
    '05-Schlagworte AG.xlsx': ('Stich- und Schlagworte alle', 'Schlagworte 1954'),
    '06-Alle-md-Texte_Schlagwörter_06-03-2020.xlsx': ('Schlagwörter',),
}
_REL_ID = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'
_CELL = re.compile(r'([A-Z]{1,3})([1-9][0-9]{0,6})')
_HEADINGS = {'schlagworte', 'schlagwörter', 'stichworte', 'stichwörter'}
_SYNONYMS = {'A': 'C', 'G': 'I', 'M': 'O', 'S': 'U', 'Z': 'AB'}


def _read(book, name, limit):
    entries = [entry for entry in book.infolist() if entry.filename == name]
    if len(entries) != 1 or entries[0].file_size > limit:
        raise ValueError(f'Missing, duplicate or oversized member: {name}')
    return book.read(entries[0])


def _xml(book, name):
    payload = _read(book, name, 8_000_000)
    if re.search(rb'<!\s*(?:DOCTYPE|ENTITY)', payload.replace(b'\x00', b''), re.IGNORECASE):
        raise ValueError(f'Unsupported XML declarations: {name}')
    return ET.fromstring(payload)


def _spreadsheet_text(element):
    if element is None:
        return ''
    return ''.join(t.text or '' for path in ('{*}t', '{*}r/{*}t')
                   for t in element.iterfind(path))


def _rows(sheet, strings):
    for row in sheet.iterfind('./{*}sheetData/{*}row'):
        values = {}
        for cell in row.iterfind('{*}c'):
            address = cell.get('r', '')
            coordinate = _CELL.fullmatch(address)
            if not coordinate or coordinate[2] != row.get('r') or cell.find('{*}f') is not None:
                continue
            kind = cell.get('t')
            value = cell.findtext('{*}v', '')
            if kind == 's':
                if not value.isascii() or not value.isdecimal() or int(value) >= len(strings):
                    raise ValueError(f'Invalid shared string index at {address}')
                value = strings[int(value)]
            elif kind == 'inlineStr':
                value = _spreadsheet_text(cell.find('{*}is'))
            elif kind != 'str':
                continue
            values[coordinate[1]] = (address, ' '.join(value.split()))
        yield values


def _sheet_terms(sheet, strings, synonyms):
    rows = iter(_rows(sheet, strings))
    empty = ('', '')
    if synonyms:
        header = next(rows, {})
        columns = {label: synonym for label, synonym in _SYNONYMS.items()
                   if header.get(synonym, empty)[1].casefold() == 'synonym'
                   and re.fullmatch(r'[1-4]\. Ebene', header.get(label, empty)[1])}
        if not columns:
            raise ValueError('Missing ISS synonym headings')
    else:
        columns = {'A': ''}
    seen = set()
    for row in rows:
        for label_column, synonym_column in columns.items():
            address, label = row.get(label_column, empty)
            if not label or label.casefold() in _HEADINGS:
                continue
            raw = row.get(synonym_column, empty)[1]
            # The workbook uses both delimiters in Synonym cells. A qualifier
            # in parentheses belongs to its term, including any punctuation.
            variants = tuple(dict.fromkeys(
                term for part in re.split(r'[;,](?![^()]*\))', raw)
                if (term := part.strip()) and term != label
            ))
            key = label, variants
            if key not in seen:
                seen.add(key)
                yield address, label, list(variants)


def _workbook_terms(content, member, titles):
    with ZipFile(io.BytesIO(content)) as book:
        rels = {r.attrib['Id']: r.attrib['Target']
                for r in _xml(book, 'xl/_rels/workbook.xml.rels')
                if r.get('TargetMode') != 'External'}
        sheets = {sheet.attrib['name']: sheet.attrib[_REL_ID]
                  for sheet in _xml(book, 'xl/workbook.xml').iterfind('./{*}sheets/{*}sheet')}
        strings = []
        if 'xl/sharedStrings.xml' in book.namelist():
            strings = [_spreadsheet_text(si)
                       for si in _xml(book, 'xl/sharedStrings.xml').iterfind('{*}si')]
        for title in titles:
            target = rels.get(sheets.get(title))
            if target is None:
                raise ValueError(f'Missing ISS workbook sheet: {title}')
            target = posixpath.normpath(target.lstrip('/') if target.startswith('/') else 'xl/' + target)
            if not target.startswith('xl/worksheets/'):
                raise ValueError(f'Invalid worksheet path: {target}')
            sheet = _xml(book, target)
            for address, label, variants in _sheet_terms(sheet, strings, member.startswith('01-')):
                yield {'label': label, 'variants': variants,
                       'source': f'{member} · {title} · {address}'}


def read_iss(path):
    """Return labels and explicit same-row variants from the recovered ZIP."""
    with ZipFile(path) as bundle:
        provenance = json.loads(_read(bundle, 'provenance.json', 100_000))
        if not isinstance(provenance, list) or any(not isinstance(row, dict) for row in provenance):
            raise ValueError('Invalid ISS workbook provenance')
        terms = []
        for member, titles in _MEMBERS.items():
            records = [row for row in provenance if row.get('member') == member]
            if len(records) != 1 or records[0].get('xlsx_integrity') != 'OK':
                raise ValueError(f'Unverified ISS workbook: {member}')
            receipt = records[0]
            content = _read(bundle, member, 2_000_000)
            if receipt.get('size') != len(content) or receipt.get('sha256') != hashlib.sha256(content).hexdigest():
                raise ValueError(f'ISS workbook fixity mismatch: {member}')
            terms.extend(_workbook_terms(content, member, titles))
        return terms
