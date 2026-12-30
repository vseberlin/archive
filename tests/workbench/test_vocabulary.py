"""Offline search additions, isolated from primary hits, OCR and evidence."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from django.db import DatabaseError
from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings

from archive_research import vocabulary as source
from archive_research.web.ui import archive_view as research
from archive_research.web.search import vocabulary as view


def tag(number, name, synonyms=(), status='+', gnd='4038825-6'):
    return dict(id=number, name=name, status=status,
                synonyms=[dict(name=label, tag_syn_sub=ref) for ref, label in synonyms],
                references=[dict(source='gnd', source_id=gnd)],
                generic={'broader': [{'name': 'Werkzeug'}]}, related=[{'name': 'Prüfung'}])


class VocabularyTests(SimpleTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / 'vocabularies'
        self.folder.mkdir()
        self.config = dict(workbench=dict(research_root=str(self.root)))
        self.enterContext(override_settings(MACHINE=self.config, PROJECT={}))
        self.enterContext(patch.object(source, 'read_iss', return_value=[
            dict(label='Messgerät', variants=[], source='06 · Schlagwörter · A2'),
            dict(label='Porträt', variants=['Portrait'], source='01 · Darstellung · A3')]))
        checked = [tag(1, 'Messgerät', [(2, 'Messinstrument'), (3, 'Ungeprüft'), (4, 'Falscher Name')]),
                   tag(2, 'Messinstrument', [(1, 'Messgerät')]), tag(3, 'Ungeprüft', status='-'),
                   tag(4, 'Anderer Name'), tag(5, 'Ohne Bezug'), tag(6, 'Röhre')]
        files = {}
        for kind, rows in [('iss', []), ('technik', [tag(20, 'Messinstrument')]), ('tags', checked),
                           ('places', [tag(30, 'Berlin-Oberschöneweide', gnd='4340895-3')]), ('open', [])]:
            path = self.folder / (kind + '.zip')
            with ZipFile(path, 'w') as archive:
                for row in rows:
                    archive.writestr(str(row['id']) + '.json', json.dumps(row))
                if kind == 'open':
                    archive.writestr('openthesaurus.txt', '# Test\nMessgerät;Messinstrument;Prüfgerät\n'
                                     'Prüfgerät;Fremdbegriff\n')
            files[kind] = dict(file=path.name, sha256=sha256(path.read_bytes()).hexdigest())
        (self.folder / 'sources.json').write_text(json.dumps(files))
        source.build(self.folder)
        self.index = self.folder / source.INDEX
        self.terms = json.loads(self.index.read_bytes())['terms']

    def test_explicit_edges_only_no_authority_merges_or_general_dictionary_chaining(self):
        hints = view._lookup(self.terms, 'Messgerät', 'tfa')
        self.assertEqual(hints['automatic'], ['Messinstrument'])
        variant, = hints['variants']
        self.assertEqual(variant['word'], 'Messinstrument')
        self.assertIn('unit=tfa', variant['url'])
        self.assertIn('q=Messinstrument', variant['url'])
        self.assertEqual(variant['sources'], ['museum-digital', 'OpenThesaurus'])
        self.assertFalse(hints['ideas'])
        self.assertNotIn('fremdbegriff', self.terms)
        self.assertEqual(view._lookup(self.terms, 'Ohne Bezug', '')['variants'], [])
        self.assertEqual(view._lookup(self.terms, 'Portrait', '')['variants'][0]['word'], 'Porträt')
        spelling = view.hints('Meßgerät', '', [])
        self.assertEqual(spelling['variants'][0]['word'], 'Messgerät')
        self.assertEqual(spelling['refs'], [])
        self.assertEqual(spelling['variants'][0]['sources'], ['Heutige Schreibweise'])
        self.assertIsNone(view._lookup({'messias': [dict(label='Messias')]}, 'Meßias', ''))
        self.assertEqual(view.hints('Berlin-Oberschöneweide', '', [])['refs'][0]['gnd'], ['4340895-3'])

    def test_rebuild_is_repeatable_and_broken_source_keeps_previous_index(self):
        before = self.index.read_bytes()
        with patch.object(source, 'atomic_write') as write:
            source.build(self.folder)
            write.assert_not_called()
        (self.folder / 'tags.zip').write_bytes(b'truncated')
        with self.assertRaisesRegex(ValueError, 'source has changed'):
            source.build(self.folder)
        self.assertEqual(self.index.read_bytes(), before)

    def test_ambiguity_and_reference_changes_block_automatic_additions(self):
        target = self.terms['messinstrument']
        subject = next(r for r in target if r['source'] == 'tags')
        for change in (dict(gnd=['999']), dict(variants=[]), dict(gnd=['1', '2'])):
            with patch.dict(subject, change):
                self.assertFalse(view._lookup(self.terms, 'Messgerät', '')['automatic'])
        technical = next(r for r in target if r['source'] == 'technik')
        with patch.dict(technical, gnd=['999']):
            self.assertFalse(view._lookup(self.terms, 'Messgerät', '')['automatic'])
        target.append(dict(source='places', label='Messinstrument', ref=10))
        self.assertFalse(view._lookup(self.terms, 'Messgerät', '')['automatic'])

    def test_identifiers_operators_and_ambiguous_context_skip_lookup(self):
        with patch.object(view, '_load') as load:
            for term in ('TFA-1234567', '55 10 485', 'ECC83', 'FSTK 1', 'RFT', 'Der Trafo',
                         'Trafo', 'Röhre', '"Messgerät"', 'Messgerät OR Radio', '-Messgerät'):
                self.assertIsNone(view.hints(term, '', []))
            load.assert_not_called()

    def test_missing_broken_and_disabled_lookup_leave_search_available(self):
        cfg = self.config['workbench']
        with patch.dict(cfg, vocabulary_enabled=False), patch.object(view, '_load') as load:
            self.assertIsNone(view.hints('Messgerät', '', []))
            load.assert_not_called()
        self.index.write_bytes(b'{')
        self.assertIsNone(view.hints('Messgerät', '', []))
        self.index.write_bytes(b'[' * 5000 + b']' * 5000)
        self.assertIsNone(view.hints('Messgerät', '', []))
        self.index.unlink()
        self.assertIsNone(view.hints('Messgerät', '', []))

    def test_one_extra_query_original_rows_and_prompt_unchanged(self):
        def hit(k, text, page):
            return dict(key=k, unit='feb', kind='extract.ocr', text=text, page=page, path='a.pdf',
                        payload=dict(source=dict(page=page, path='a.pdf')))
        original = [hit('a', 'Messgerät', 1)]
        rows = [dict(hit('bundle', 'Messinstrument', None), path=''),
                hit('a', 'Messinstrument', 1), hit('b', 'Meßinstrumente', 2),
                hit('c', 'Messinstrument', 2), hit('d', 'Messgeräte und Messinstrumente', 3)]
        with (patch.object(view.transaction, 'atomic'),
              patch.object(view.archive_search, 'text_hits', return_value=rows) as lookup):
            result = view.hints('Messgera\u0308t', 'feb', original)
        lookup.assert_called_once_with('"Messinstrument"', 'feb', limit=20, exclude=view.historical.staff_only)
        self.assertEqual([r['key'] for r in original], ['a'])
        extra, = result['hits']
        self.assertEqual((extra['key'], extra['via']), ('b', 'Meßinstrumente'))
        context = dict(q='Messgerät', unit='feb', hits=original, vocabulary=result)
        self.assertFalse(research.evidence_prompt(context))
        html = render_to_string('research_web/research.html', context)
        self.assertIn('GND 4038825-6', html)
        self.assertIn('Meßinstrumente', html)
        self.assertIn('unit=feb', html)
        self.assertLess(html.index('Fundstellen für'), html.index('Auch gefunden über'))

    def test_only_mapped_trafo_pdf_and_scan_share_a_leaf(self):
        image = dict(unit='trafo', path='scan.tif', key='ocr', page=6)
        pdf = dict(unit='trafo', path='access.pdf', key='native', page=6,
                   payload=dict(related_source=dict(path='scan.tif', page=6)))
        self.assertNotEqual(view._leaf(image), view._leaf(pdf))
        pdf['payload']['related_source_map'] = dict(selector='leaf6')
        self.assertEqual(view._leaf(image), view._leaf(pdf))
        self.assertNotEqual(view._leaf(dict(image, page=7)), view._leaf(pdf))

    def test_optional_query_failure_is_contained(self):
        with (patch.object(view.transaction, 'atomic') as savepoint,
              patch.object(view.archive_search, 'text_hits', side_effect=DatabaseError('timeout'))):
            self.assertIsNone(view.hints('Messgerät', '', []))
            savepoint.assert_called_once_with(using='workbench')

    def test_literal_word_part_search_does_not_consult_vocabulary(self):
        context = dict(q='Messgerät', unit='feb', item='', bild='', after='')
        with (patch.object(research.search, 'coverage', return_value=[]),
              patch.object(research.search, 'text_hits', return_value=[]) as hits,
              patch.object(research.caption_review, 'configured_store', return_value=None),
              patch.object(view, 'hints') as hints):
            research._results(SimpleNamespace(GET={'wortteil': '1'}), context)
            hits.assert_called_once_with('Messgerät', 'feb', limit=41, word_part=True)
            hints.assert_not_called()
