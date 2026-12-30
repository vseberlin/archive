"""Article evidence remains inside the cited column and physical leaf."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from django.test import SimpleTestCase
from archive_research.web.research.article_reading import SPACE, article_for_detail


class ArticleReadingTests(SimpleTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        path = self.root / 'wf-sender/map.json'
        path.parent.mkdir()
        def word(text, x, y, line):
            return {'flow': 1, 'block': 1, 'line': line, 'text': text, 'box_xyxy': [x,y,x+8,y+5]}
        source = {'root':'holdings', 'path':'units/wf-sender/example.pdf','page':2,'sha256':'a'*64}
        words = [word('end',55,78,2), word('heading',64,51,0), word('wrong-column',28,64,1),
                 word('body',68,64,1), word('beyond',60,88,3), word('Article',55,64,1)]
        mapped = {'page_key':'p002','pdf_leaf':2,'source_relative_path':source['path'],
                  'source_sha256':source['sha256'],'pdf_dimensions_pt':[100,100],
                  'positioned_text':{'word_count':len(words),'native_words':words}}
        data = json.dumps({'coordinate_space':SPACE, 'pages':[mapped]}).encode()
        path.write_bytes(data)
        self.page = {'result':{'root':'research','path':'wf-sender/map.json','selector':'/pages/0',
                               'sha256':hashlib.sha256(data).hexdigest()},'source':source,'page_key':'p002',
                     'pdf_dimensions_pt':[100,100], 'coordinate_space':SPACE}

    def reading(self):
        return article_for_detail(self.page, (.5,.1,.4,.75), (53,50,78,57), self.root, {})

    def test_scopes_words_before_reassembling_lines_in_print_order(self):
        self.assertEqual(self.reading(), {'text':'Article body\nend','count':2,'leaf':2})

    def test_retained_word_marks_survive_only_a_publication_block(self):
        from archive_research.web.search.text_evidence import page_marks

        source = self.page['source']
        leaf = dict(source=source, index=2, member=7, kind='pdf', units='pdf-points',
                    origin='top-left', width=100, height=100)
        region = dict(units='normalized', origin='top-left', x=.25, y=.5, width=.125, height=.125)
        data = json.dumps(dict(result=dict(page=leaf), display_rotation=0,
                               words=[dict(text='Montage', region=region)])).encode()
        (self.root / 'wf-sender/words.json').write_bytes(data)
        result = dict(root='research', path='wf-sender/words.json', selector='/words',
                      sha256=hashlib.sha256(data).hexdigest(), physical_page=2, source_member=7)
        passage = dict(payload=dict(source=source, result=result, method='pdf-text'),
                       page=dict(payload=self.page), text='Montage')
        with self.settings(MACHINE={'workbench': {'research_root': self.root}}):
            self.page['source'] = dict(source, access_restriction='publication blocked')
            self.assertEqual(page_marks(passage, 'Montage'), ([[.25, .5, .125, .125]], ''))
            for changed in (dict(source, access_restriction='closed'), dict(source, page=3)):
                self.page['source'] = changed
                self.assertEqual(page_marks(passage, 'Montage')[0], [])

    def test_changed_leaf_or_map_is_withheld(self):
        self.page['source']['page']=3
        with self.assertRaises(ValueError):
            self.reading()
        self.page['source']['page']=2
        self.page['result']['sha256']='f'*64
        with self.assertRaises(ValueError):
            self.reading()
