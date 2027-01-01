from hashlib import sha256
from unittest import TestCase

from benchmarks.passage_validation import compare_pdf_page, diary_crosswalk, directory_entry


class PassageValidationTests(TestCase):
    def test_compare_both_sides_and_exact_edition(self):
        edition = dict(index=2, pages=9, sha256='a' * 64)
        row = dict(raw='Büro 42', box=[.1, .2, .5, .1], sha=edition['sha256'], leaf=3, page='2/3')
        self.assertTrue(directory_entry(dict(row=row), edition))
        for change in (dict(pair='pair'), dict(side='left'), dict(box=None),
                       dict(box=[.8, .2, .4, .1]), dict(sha='b' * 64), dict(page='1/3'),
                       dict(raw=' '), dict(leaf=10, page='2/10')):
            with self.subTest(change=change):
                self.assertFalse(directory_entry(dict(row=row | change), edition))

    def test_word_sequence_and_page_geometry_are_independent(self):
        reading = dict(unit='fixture', path='a.pdf', source_sha='c' * 64, page=2)
        src = dict(root='holdings', path='a.pdf', sha256='c' * 64, page=2)
        page = dict(unit='fixture', source=src, text='März 1948', geometry_valid=False,
                    words=[dict(text='März'), dict(text='1948')])
        expected = sha256('März1948'.encode()).hexdigest()
        self.assertEqual(compare_pdf_page(reading, page, expected), 'page_only')
        self.assertEqual(compare_pdf_page(reading, page | dict(geometry_valid=True), expected), 'positioned')
        self.assertEqual(compare_pdf_page(reading, page, '0' * 64), 'different_text')
        blank = page | dict(text='', words=[])
        self.assertEqual(compare_pdf_page(reading, blank, expected), 'no_embedded_words')
        with self.assertRaises(ValueError):
            compare_pdf_page(reading, page | dict(text='1948 März'), expected)
        for change in (dict(unit='other'), dict(page=1), dict(path='b.pdf'), dict(source_sha='f' * 64)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                compare_pdf_page(reading | change, page, expected)

    def test_identifiers_are_not_interchangeable(self):
        row = dict(book='catalogue', draft_record='draft', object_id='prepared')
        second = dict(book='different', draft_record='other', object_id='separate')
        self.assertEqual(len(diary_crosswalk([row, row, second])), 2)
        for field in row:
            with self.subTest(field=field), self.assertRaises(ValueError):
                diary_crosswalk([row, second | {field: row[field]}])
        with self.assertRaises(ValueError):
            diary_crosswalk([row | dict(book='')])
