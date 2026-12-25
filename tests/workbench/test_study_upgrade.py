"""Round-trip synthetic 4803990 journals without a second checkout or database."""
from contextlib import nullcontext
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.test import RequestFactory, SimpleTestCase

from archive_research.web.history import caption_review, study_findings as study
from archive_research.web.history.workbench_reviews import ReviewStore
from archive_research.web.research import photo_study
from archive_research.web.ui import study_view


class UpgradeTests(SimpleTestCase):
    def setUp(self):
        pack = json.loads(Path(__file__).with_name('legacy_studies_4803990.json').read_text())
        self.photo, self.crop = pack['photo'], pack['crop']
        self.examples = pack['studies']
        self.root, self.key = self.photo['key'], self.crop['key']
        self.line, = self.crop['captions']
        self.store = ReviewStore(Path(self.enterContext(TemporaryDirectory())))
        self.enterContext(patch.object(caption_review, 'configured_store', return_value=self.store))
        self.enterContext(patch.object(photo_study.search, 'get_photo', return_value=self.photo))
        self.get_crop = self.enterContext(patch.object(photo_study.search, 'get_crop', return_value=self.crop))
        self.enterContext(patch.object(photo_study.search, 'get_passage', return_value=self.line))
        self.enterContext(patch.object(study_view.research_links, 'study'))
        self.enterContext(patch.object(study.authored, 'enabled', return_value=True))
        self.enterContext(patch.object(study_view, 'shell_context', return_value={'workbench_enabled':True}))
        self.enterContext(patch.object(study_view, 'connections'))
        self.enterContext(patch.object(study, 'connections'))
        self.enterContext(patch.object(study.transaction, 'atomic', side_effect=lambda **kw:nullcontext()))
        self.enterContext(patch.object(study.authored, '_lock_projection'))
        journal = self.enterContext(patch.object(study.authored, 'Journal', autospec=True)).return_value
        journal.read.side_effect = lambda:self.data
        journal.append.side_effect = self.append
        self.factory = RequestFactory()
        self.user = SimpleNamespace(is_staff=True, is_authenticated=True, get_username=lambda:'reviewer')

    def load(self, status='accepted', action='link'):
        example = self.examples[status]
        self.store.path.write_bytes(b''.join(study.line(row) for row in example['reviews']))
        self.store.path.chmod(0o600)
        self.store.__dict__.pop('_index', None)
        self.data = study.line(example[action])
        self.case = example[action]['source']
        self.plan = example[action]['plan']
        return self.resolve()

    def append(self, before, suffix):
        self.assertEqual(self.data, before)
        self.data += suffix

    def resolve(self):
        return photo_study.current_evidence(self.case)(self.key)

    def hits(self):
        return study.matches(self.data, '', self.key, resolver_for=photo_study.current_evidence)

    def post(self, action='edit', key='title', revision=1, **kw):
        cmd = dict(action=action, key=key, text='Titel', revision=revision, bindings={}, plan=self.plan)
        req = self.factory.post('/recherche/foto/', {**cmd, **kw}, content_type='application/json')
        req.user = self.user
        return study_view.study(req, photo_key=self.root)

    def get(self, **params):
        req = self.factory.get('/recherche/foto/', params)
        req.user = self.user
        return study_view.study(req, photo_key=self.root)

    def test_exact_legacy_citations_reopen_and_save_current_binding(self):
        for status in ('accepted','unsure','unreviewed'):
            with self.subTest(status=status):
                item = self.load(status)
                before = self.data
                hits = self.hits()
                self.assertEqual(len(hits), 1)
                hit, = hits
                self.assertEqual(hit['open'], status=='unsure')
                self.assertEqual(item['confirmedPrint'], status=='accepted')
                self.assertEqual(self.data, before)
                self.assertEqual(self.post().status_code, 200)
                self.assertTrue(self.data.startswith(before))
                saved = study.history(self.data, self.case)[-1]['state']['sources'][self.key]
                self.assertEqual(saved['revision'], item['revision'])
                self.assertEqual(len(self.hits()), 1)
                self.assertEqual(self.post().status_code, 409)

    def test_dismissal_filters_before_followup_and_can_be_restored(self):
        item = self.load('accepted', 'ignore')
        before = self.data
        def prepare(bundle, key, purpose):
            candidate = dict(profile='issue', payload=dict(region_key=self.key), key='vector')
            self.assertFalse(bundle['eligible'](candidate, visual=True))
            bundle.update(groups=[], warnings=[], images=[candidate])
            return ()
        with patch.object(photo_study.photo_suggestions, 'prepare', side_effect=prepare):
            self.assertEqual(json.loads(self.get(method='Lokal',q='compare').content)['items'], [])
        self.assertEqual(self.get(candidate=self.key).status_code, 200)
        self.assertEqual(before, self.data)
        previous = json.loads(before)['state']['ignored'][self.key]['revision']
        self.assertEqual(self.post('unignore',self.key,bindings={self.key:previous}).status_code, 409)
        self.assertEqual(before, self.data)
        self.assertEqual(self.post('unignore',self.key,bindings={self.key:item['revision']}).status_code, 200)
        self.assertEqual(self.get(candidate=self.key).status_code, 200)
        self.assertNotIn(self.key, study.history(self.data,self.case)[-1]['state']['ignored'])

    def test_compatible_dismissal_carried_forward_only_on_new_save(self):
        item = self.load('unsure','ignore')
        before = self.data
        self.assertEqual(self.post().status_code, 200)
        self.assertTrue(self.data.startswith(before))
        rows = study.history(self.data,self.case)
        self.assertTrue(study.ignored(rows[-1]['state'],self.key,item['revision']))
        self.assertEqual(self.post('undo','',2).status_code,200)
        self.assertTrue(study.ignored(study.history(self.data,self.case)[-1]['state'],self.key,item['revision']))

    def test_missing_history_cannot_establish_an_empty_legacy_binding(self):
        self.load('unreviewed')
        with patch.object(caption_review, 'configured_store', return_value=None):
            self.blocked()

    def test_undo_rechecks_historical_binding(self):
        item = self.load()
        self.data += study.line(self.examples['accepted']['unlink'])
        self.assertEqual(self.post('undo','',2).status_code, 200)
        self.assertEqual(self.resolve()['revision'], item['revision'])
        self.assertEqual(len(self.hits()), 1)
        self.assertEqual(self.post('undo','',2).status_code, 409)

    def blocked(self):
        before = self.data
        self.assertFalse(self.hits())
        self.assertEqual(self.post().status_code, 409)
        self.assertEqual(before, self.data)

    def test_old_empty_review_does_not_authorize_rejection_or_overflow(self):
        for status in ('rejected','overflow'):
            self.load(status)
            self.blocked()

    def test_new_request_cannot_supply_a_legacy_token(self):
        self.load()
        token = self.examples['accepted']['link']['state']['sources'][self.key]['revision']
        self.assertEqual(self.post('pin',self.key,bindings={self.key:token}).status_code,409)

    def test_changed_photo_does_not_enter_the_resolver_cache(self):
        self.load('unreviewed', 'ignore')
        self.photo['digest'] = 'f'*64
        resolve = photo_study.current_evidence(self.case)
        for _ in range(2):
            with self.assertRaises(study.ReviewConflict):
                resolve(self.key)
        rows = study.history(self.data, self.case)
        self.assertEqual(study.binding_status(rows,-1,'ignored',self.key,resolve)[0], 'changed')
        self.assertEqual(self.get(candidate=self.key).status_code, 409)

    def test_changed_sources_or_missing_crop_block_save(self):
        for record in (self.photo, self.crop, self.crop['page'], self.line):
            self.load()
            with patch.dict(record, digest='f'*64):
                self.blocked()
        self.get_crop.return_value = None
        self.blocked()

    def test_incomplete_candidate_list_cannot_prove_legacy_equivalence(self):
        self.load()
        self.crop['payload']['caption_candidates'].append('missing')
        self.blocked()

    def test_changed_role_reading_or_pair_cannot_reuse_legacy_digest(self):
        for change in ('role','reading','rejected','unsure'):
            self.load()
            if change in ('role','reading'):
                for text in ('Neue Lesung','Abteilung: TT 9'):
                    state = self.store.line(self.crop,self.line)
                    self.store.save_line(self.crop,self.line,binding=state['binding'],
                        relationship_revision=state['relationship']['revision'],
                        transcription_revision=state['transcription']['revision'],
                        role='heading' if change=='role' else 'caption',text=text,author='reviewer')
            else:
                state = self.store.match(self.photo,self.crop)
                self.store.save_match(self.photo,self.crop,binding=state['binding'],revision=state['revision'],
                                      status=change,reason='test',author='reviewer')
            self.blocked()

    def test_changed_dismissal_cannot_transfer(self):
        self.load('accepted','ignore')
        self.crop['digest']='f'*64
        self.assertEqual(self.get(candidate=self.key).status_code,409)
        self.assertEqual(self.post().status_code,200)
        saved = study.history(self.data,self.case)[-1]['state']
        self.assertFalse(study.ignored(saved,self.key,self.resolve()['revision']))
