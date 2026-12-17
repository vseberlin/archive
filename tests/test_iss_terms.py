import hashlib
import io
import json
import unittest
from xml.sax.saxutils import escape, quoteattr
from zipfile import ZipFile

from archive_research import iss_terms


_REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
_INTRO = '01-Thesaurus-Probe-Industriesalon.xlsx'
_FEB = '04-Schlagworte_aus_FEB_008_Industriesalon.xlsx'
_AG = '05-Schlagworte AG.xlsx'
_MARCH = '06-Alle-md-Texte_Schlagwörter_06-03-2020.xlsx'


def _workbook(sheets):
    content = io.BytesIO()
    with ZipFile(content, 'w') as book:
        workbook = []
        relationships = []
        for index, (title, rows) in enumerate(sheets.items(), 1):
            workbook.append(f'<sheet name={quoteattr(title)} r:id="r{index}"/>')
            part = f'worksheets/{index}.xml'
            target = f'/xl/{part}' if index % 2 else part
            relationships.append(f'<Relationship Id="r{index}" Target="{target}"/>')
            sheet_rows = []
            for number, columns in enumerate(rows, 1):
                cells = []
                for column, value in columns.items():
                    if value is None:
                        cells.append(f'<c r="{column}{number}" t="s"><v>0</v></c>')
                    else:
                        cells.append(f'<c r="{column}{number}" t="inlineStr"><is>'
                                     f'<t>{escape(value)}</t></is></c>')
                sheet_rows.append(f'<row r="{number}">{"".join(cells)}</row>')
            book.writestr(f'xl/{part}', f'<worksheet><sheetData>{"".join(sheet_rows)}</sheetData></worksheet>')
        book.writestr('xl/workbook.xml', f'<workbook xmlns:r="{_REL}"><sheets>'
                      f'{"".join(workbook)}</sheets></workbook>')
        book.writestr('xl/_rels/workbook.xml.rels', f'<Relationships>{"".join(relationships)}</Relationships>')
        book.writestr('xl/sharedStrings.xml', '<sst><si><r><t>Röhren</t></r><r><t>technik</t></r></si></sst>')
    return content.getvalue()


def _bundle(update_receipts=lambda receipts: None, missing_sheet=False):
    intro = ({'G': '2. Ebene', 'I': 'Synonym', 'Z': '4. Ebene', 'AB': 'Synonym'},
             {'G': '  Licht bild  ', 'H': 'definition', 'I': 'Foto (Abzug, Papier); Fotografie, Photo',
              'M': 'Unrelated', 'Z': 'Fotopapier'},
             {'I': 'orphan variant', 'AB': 'other orphan'})
    books = {
        _INTRO: {'Fotografie': intro, 'Perspektive (Ansicht)': intro[:1],
                 'Darstellungstyp': intro[:1], 'Arbeit': intro},
        _FEB: {'Tabelle1': ({'A': 'B18M1, Elektronenröhre', 'B': 'definition'},)},
        _AG: {'Stich- und Schlagworte alle': ({'A': 'Schlagworte'}, {'A': 'Charakterograph'}),
              'Schlagworte 1954': ({'A': 'Untersicht'},)},
        _MARCH: {'alle md Texte': ({'A': 'Ignored metadata'},), 'Schlagwörter': (
            {'A': None, 'B': 'ignored B'}, {'A': 'Röhrentechnik'}, {'A': 'Adapter'}),
            'Other': ({'A': 'Ignored worksheet'},)},
    }
    if missing_sheet:
        del books[_MARCH]['Schlagwörter']
    content = io.BytesIO()
    with ZipFile(content, 'w') as bundle:
        receipts = []
        for member, sheets in books.items():
            workbook = _workbook(sheets)
            bundle.writestr(member, workbook)
            receipts.append({'member': member, 'xlsx_integrity': 'OK',
                             'sha256': hashlib.sha256(workbook).hexdigest(), 'size': len(workbook)})
        bad = '21-corrupt-original.xlsx'
        bundle.writestr(bad, b'invalid')
        receipts.append({'member': bad, 'xlsx_integrity': 'BAD'})
        update_receipts(receipts)
        bundle.writestr('provenance.json', json.dumps(receipts))
    content.seek(0)
    return content


class IssTermsTest(unittest.TestCase):
    def test_curated_workbook_locations_and_explicit_variants(self):
        terms = iss_terms.read_iss(_bundle())
        self.assertEqual(terms, [
            {'label': 'Licht bild', 'variants': ['Foto (Abzug, Papier)', 'Fotografie', 'Photo'],
             'source': f'{_INTRO} · Fotografie · G2'},
            {'label': 'Fotopapier', 'variants': [], 'source': f'{_INTRO} · Fotografie · Z2'},
            {'label': 'B18M1, Elektronenröhre', 'variants': [], 'source': f'{_FEB} · Tabelle1 · A1'},
            {'label': 'Charakterograph', 'variants': [], 'source': f'{_AG} · Stich- und Schlagworte alle · A2'},
            {'label': 'Untersicht', 'variants': [], 'source': f'{_AG} · Schlagworte 1954 · A1'},
            {'label': 'Röhrentechnik', 'variants': [], 'source': f'{_MARCH} · Schlagwörter · A1'},
            {'label': 'Adapter', 'variants': [], 'source': f'{_MARCH} · Schlagwörter · A3'},
        ])

    def test_rejects_bad_selected_workbook_provenance(self):
        for key, value in [('sha256', '0' * 64), ('size', 1), ('xlsx_integrity', 'BAD')]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                iss_terms.read_iss(_bundle(lambda receipts: receipts[0].update({key: value})))
        with self.assertRaises(ValueError):
            iss_terms.read_iss(_bundle(lambda receipts: receipts.append(receipts[0])))

    def test_rejects_missing_keyword_sheet(self):
        with self.assertRaisesRegex(ValueError, 'Schlagwörter'):
            iss_terms.read_iss(_bundle(missing_sheet=True))
