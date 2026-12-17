"""Disposable review history checks without an archive mount or projection database."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from archive_research.common import ReviewError, atomic_write
from archive_research.web.workbench_reviews import (
    BULK_DISMISS_LIMIT, BULK_DISMISS_REASON, HISTORY_NAME, ReviewConflict, ReviewStore, review_root,
)
from archive_research.workbench_inputs import _key


def _research_file(name, **selectors):
    return {'root': 'research', 'path': f'wf-sender/{name}', 'sha256': 'c' * 64, **selectors}


def _fixtures():
    photo = {'key': _key('tfa', 'catalogue.objects', 'TFA-1'), 'payload': {'metadata': {
        'master_relative_path': 'masters/TFA-1.tif', 'master_sha256': 'a' * 64,
        'access_relative_path': 'export/TFA-1.jpg', 'access_sha256': 'b' * 64,
    }}}
    page_key = 'issue-p002'
    source = {'root': 'holdings', 'path': 'units/wf-sender/masters/issue.pdf', 'page': 2,
              'sha256': 'd' * 64, 'representation': 'master'}
    basis = {'source': source, 'coordinate_space': 'pdf CropBox points, top-left'}
    page = {'key': _key('wf-sender', 'page', page_key), 'payload': {**basis, 'pdf_dimensions_pt': [100, 100]}}
    passage = {'key': _key('wf-sender', 'passage', 'caption', page_key, 'line1'), 'page': page,
               'text': 'M0ntage', 'payload': {**basis, 'method': 'caption', 'caption_id': 'line1',
               'page_key': page_key, 'box_pdf_pt_xyxy': [10, 52, 50, 56],
               'result': _research_file('captions.json', selector='/pages/1/caption_candidates/0')}}
    crops = []
    for number in (1, 2, 3):
        crop_key = f'crop{number}'
        crops.append({'key': _key('wf-sender', 'region', 'wf-figure', crop_key), 'page': page,
                      'captions': [{key: value for key, value in passage.items() if key != 'page'}],
                      'payload': {**basis, 'method': 'wf-figure', 'crop_key': crop_key, 'page_key': page_key,
                                  'box_pdf_pt_xyxy': [10 * number, 4, 50, 50],
                                  'result': _research_file('crops.zip', member='regions.json',
                                                           selector=f'/rows/{number}'),
                                  'crop': _research_file('crops.zip', member=f'views/{crop_key}.png',
                                                         member_sha256='e' * 64),
                                  'caption_result': _research_file('captions.json',
                                                                   selector=f'/pages/1/figures/{number}')}})
    return photo, *crops, passage


class WorkbenchReviewTest(unittest.TestCase):
    def setUp(self):
        owner = TemporaryDirectory()
        self.addCleanup(owner.cleanup)
        self.root = Path(owner.name)
        self.photo, self.crop, self.other_crop, self.third_crop, self.passage = _fixtures()
        self.path = self.root / HISTORY_NAME
        self.store = ReviewStore(self.root)

    def _match(self, state, status, *, author='reviewer', photo=None, crop=None, reason=''):
        return self.store.save_match(photo or self.photo, crop or self.crop, binding=state['binding'],
                                     revision=state['revision'], status=status, reason=reason, author=author)

    def _line(self, state, role, text=None, *, author='reviewer', crop=None, passage=None):
        return self.store.save_line(crop or self.crop, passage or self.passage, binding=state['binding'],
                                    relationship_revision=state['relationship']['revision'],
                                    transcription_revision=state['transcription']['revision'], role=role,
                                    text=text, author=author)

    def _dismiss(self, anchor, *, crops=None, bindings=None, author='reviewer'):
        crops = [self.other_crop, self.third_crop] if crops is None else crops
        if bindings is None:
            bindings = {crop['key']: self.store.match(self.photo, crop)['binding'] for crop in crops}
        return self.store.dismiss_matches(self.photo, crops, expected_bindings=bindings, author=author,
                                          confirmed=(self.crop, anchor['binding'], anchor['revision']))

    def test_baseline_decision_preserves_existing_reviews_and_retries(self):
        match = self._match(self.store.match(self.photo, self.crop), 'accepted')
        evidence = {'id': 1, 'title': 'Zeitungsfoto', 'question': 'Wer ist abgebildet?', 'locator': 'PDF-Blatt 6',
                    'source': 'units/wf-sender/masters/issue.pdf'}
        initial = self.store.baseline(evidence)
        decision = {'binding': initial['binding'], 'revision': 0, 'status': 'bearbeitet', 'author': 'reviewer',
                    'finding': '  Eine Montagegruppe.\r\nKeine Namensnennung. ', 'citation': ' WF-Sender, S. 6 ',
                    'metrics': {'known': 'nein', 'minutes': '1.5', 'decisions': 1, 'corrections': 0, 'reopens': 2}}
        saved = self.store.save_baseline(evidence, **decision)
        self.assertEqual(saved['revision'], 1)
        current = saved['current']
        self.assertEqual(current['evidence'], evidence)
        self.assertEqual(current['finding'], 'Eine Montagegruppe.\nKeine Namensnennung.')
        self.assertEqual(current['citation'], 'WF-Sender, S. 6')
        self.assertEqual(current['metrics'], decision['metrics'])

        reopened = ReviewStore(self.root)
        self.assertEqual(reopened.match(self.photo, self.crop), match)
        with patch('archive_research.web.workbench_reviews.atomic_write') as write:
            self.assertEqual(reopened.save_baseline(evidence, **decision), saved)
            with self.assertRaises(ReviewConflict):
                reopened.save_baseline(evidence, **{**decision, 'author': 'other'})
            write.assert_not_called()

        revised = reopened.save_baseline(evidence, **{**decision, 'revision': 1, 'status': 'offen', 'citation': '',
                                                      'metrics': None})
        self.assertEqual(revised['revision'], 2)
        self.assertEqual(revised['current']['metrics'], {})
        with self.assertRaises(ReviewConflict):
            self.store.save_baseline(evidence, **{**decision, 'revision': 1, 'finding': 'Anderer Befund'})
        changed = {**evidence, 'question': 'Wann wurde das Foto veröffentlicht?'}
        stale = reopened.baseline(changed)
        self.assertTrue(stale['stale'])
        self.assertIsNone(stale['current'])
        self.assertEqual(stale['history'], revised['history'])
        with self.assertRaises(ReviewConflict):
            reopened.save_baseline(changed, **{**decision, 'binding': stale['binding'], 'revision': 2})

    def test_baseline_rejects_invalid_decisions_without_writing(self):
        evidence = {'id': 2, 'title': 'Foto', 'question': 'Wann aufgenommen?', 'locator': 'Rückseite',
                    'source': 'intake/example.jpg'}
        initial = self.store.baseline(evidence)
        decision = {'binding': initial['binding'], 'revision': 0, 'status': 'zurückgestellt', 'author': 'reviewer',
                    'finding': 'Datum unlesbar', 'citation': ''}
        for invalid in ({'status': 'bearbeitet'}, {'status': 'done'}, {'finding': ' \n '},
                        {'metrics': {'minutes': '-1'}}, {'metrics': {'decisions': True}},
                        {'metrics': {'known': 'vielleicht'}}, {'metrics': {'other': 1}}):
            with self.subTest(invalid=invalid), self.assertRaises(ReviewError):
                self.store.save_baseline(evidence, **{**decision, **invalid})
        with self.assertRaises(ReviewError):
            self.store.baseline({**evidence, 'source': '/private/example.jpg'})
        self.assertFalse(self.path.exists())

    def test_bulk_dismissal_preserves_the_anchor_and_retries_without_writing(self):
        anchor = self._match(self.store.match(self.photo, self.crop), 'accepted')
        previous = self.path.read_bytes()
        with patch('archive_research.web.workbench_reviews.atomic_write', wraps=atomic_write) as write:
            saved = self._dismiss(anchor)
            self.assertEqual(self._dismiss(anchor), saved)
            write.assert_called_once()
        reopened = ReviewStore(self.root)
        self.assertEqual(reopened.match(self.photo, self.crop), anchor)
        self.assertTrue(self.path.read_bytes().startswith(previous))
        operations = [json.loads(row) for row in self.path.read_bytes()[len(previous):].splitlines()]
        self.assertEqual(len(operations), 2)
        for operation, crop in zip(operations, [self.other_crop, self.third_crop], strict=True):
            self.assertEqual((operation['schema'], operation['metadata_adopted']), (1, False))
            self.assertEqual(len(operation['records']), 1)
            reviewed = reopened.match(self.photo, crop)
            self.assertEqual(reviewed, saved[crop['key']])
            self.assertEqual(reviewed['revision'], 1)
            self.assertEqual(reviewed['current']['status'], 'rejected')
            self.assertEqual(reviewed['current']['reason'], BULK_DISMISS_REASON)

    def test_bulk_dismissal_rejects_concurrent_target_changes(self):
        anchor = self._match(self.store.match(self.photo, self.crop), 'accepted')
        bindings = {crop['key']: self.store.match(self.photo, crop)['binding']
                    for crop in (self.other_crop, self.third_crop)}
        concurrent = ReviewStore(self.root)
        state = concurrent.match(self.photo, self.third_crop)
        concurrent.save_match(self.photo, self.third_crop, binding=state['binding'], revision=0,
                              status='unsure', author='other')
        previous = self.path.read_bytes()
        with self.assertRaises(ReviewConflict):
            self._dismiss(anchor, bindings=bindings)
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertEqual(ReviewStore(self.root).match(self.photo, self.other_crop)['revision'], 0)

    def test_bulk_dismissal_rejects_a_mixed_retry(self):
        anchor = self._match(self.store.match(self.photo, self.crop), 'accepted')
        self._dismiss(anchor, crops=[self.third_crop])
        previous = self.path.read_bytes()
        with self.assertRaises(ReviewConflict):
            self._dismiss(anchor)
        self.assertEqual(self.path.read_bytes(), previous)

    def test_bulk_dismissal_rechecks_confirmed_revision_under_lock(self):
        initial = self.store.match(self.photo, self.crop)
        anchor = self._match(initial, 'accepted')
        with self.assertRaises(ReviewConflict):
            self._dismiss(initial)
        concurrent = ReviewStore(self.root)
        concurrent.save_match(self.photo, self.crop, binding=anchor['binding'], revision=anchor['revision'],
                              status='accepted', reason='Neue Begründung', author='other')
        previous = self.path.read_bytes()
        with self.assertRaises(ReviewConflict):
            self._dismiss(anchor)
        self.assertEqual(self.path.read_bytes(), previous)

    def test_bulk_dismissal_with_legacy_anchor_rejects_changed_evidence(self):
        anchor = self.store.match(self.photo, self.crop)
        crops = [self.other_crop, self.third_crop]
        bindings = {crop['key']: self.store.match(self.photo, crop)['binding'] for crop in crops}
        changed_crop = deepcopy(self.third_crop)
        changed_crop['payload']['crop']['member_sha256'] = 'f' * 64
        with self.assertRaises(ReviewConflict):
            self._dismiss(anchor, crops=[self.other_crop, changed_crop], bindings=bindings)
        self.assertFalse(self.path.exists())
        self._dismiss(anchor, bindings=bindings)
        self.assertEqual(self.store.match(self.photo, self.crop), anchor)

    def test_bulk_dismissal_rejects_invalid_target_sets(self):
        anchor = self._match(self.store.match(self.photo, self.crop), 'accepted')
        previous = self.path.read_bytes()
        for crops in ([], [self.crop], [self.other_crop, self.other_crop], [self.third_crop] * (BULK_DISMISS_LIMIT + 1)):
            with self.subTest(count=len(crops)), self.assertRaises(ReviewError):
                self._dismiss(anchor, crops=crops)
        with self.assertRaises(ReviewError):
            self._dismiss(anchor, bindings={})
        self.assertEqual(self.path.read_bytes(), previous)

    def test_bulk_dismissal_retry_after_atomic_replace_failure(self):
        anchor = self._match(self.store.match(self.photo, self.crop), 'accepted')
        previous = self.path.read_bytes()
        with patch('archive_research.web.workbench_reviews.atomic_write', side_effect=OSError('pre-replacement')):
            with self.assertRaisesRegex(OSError, 'pre-replacement'):
                self._dismiss(anchor)
        self.assertEqual(self.path.read_bytes(), previous)

        def fail_after_replacement(path, data):
            atomic_write(path, data)
            raise OSError('post-replacement')

        with patch('archive_research.web.workbench_reviews.atomic_write', side_effect=fail_after_replacement):
            with self.assertRaisesRegex(OSError, 'post-replacement'):
                self._dismiss(anchor)
        replacement = self.path.read_bytes()
        self.assertEqual(len(replacement.splitlines()), 3)
        self.assertEqual(len(self._dismiss(anchor)), 2)
        self.assertEqual(self.path.read_bytes(), replacement)

    def test_match_reloads_history_and_retries_without_adding_a_revision(self):
        before = self.store.match(self.photo, self.crop)
        self.assertIsNone(before['current'])
        self.assertFalse(self.path.exists())
        first = self._match(before, 'unsure', reason='Unklare Rasterung')
        self.assertEqual(self._match(before, 'unsure', reason='Unklare Rasterung'), first)
        with self.assertRaises(ReviewConflict):
            self._match(before, 'accepted', author='second-reviewer')
        revised = self._match(first, 'rejected', author='second-reviewer')
        self.assertEqual(revised['revision'], 2)
        self.assertEqual(revised['current']['supersedes'], 1)
        self.assertEqual(revised['history'][0]['author'], 'reviewer')
        self.assertEqual(revised['history'][1]['author'], 'second-reviewer')
        self.assertEqual(revised['history'][0]['reason'], 'Unklare Rasterung')
        self.assertEqual(revised['current']['evidence']['photo']['source']['sha256'], 'a' * 64)
        self.assertEqual(revised['current']['evidence']['crop']['image']['member_sha256'], 'e' * 64)
        self.assertEqual(revised, ReviewStore(self.root).match(self.photo, self.crop))
        self.assertIsNone(self.store.match(self.photo, self.other_crop)['current'])
        with TemporaryDirectory() as destination:
            relocated = Path(destination)
            self.path.rename(relocated / HISTORY_NAME)
            self.assertEqual(revised, ReviewStore(relocated).match(self.photo, self.crop))

    def test_one_line_correction_is_reused_and_roles_are_crop_specific(self):
        before = self.store.line(self.crop, self.passage)
        other_before = self.store.line(self.other_crop, self.passage)
        saved = self._line(before, 'caption', 'Montage')
        operations = [json.loads(row) for row in self.path.read_text().splitlines()]
        self.assertEqual(len(operations), 1)
        self.assertFalse(operations[0]['metadata_adopted'])
        self.assertEqual([record['kind'] for record in operations[0]['records']], ['relationship', 'transcription'])
        self.assertEqual(operations[0]['records'][1]['evidence']['line']['raw_ocr'], 'M0ntage')
        self.assertEqual(operations[0]['records'][1]['evidence']['line']['source']['page'], 2)
        self.assertEqual(operations[0]['records'][1]['evidence']['line']['box_pdf_pt_xyxy'], [10, 52, 50, 56])
        self.assertEqual(self._line(before, 'caption', 'Montage'), saved)
        with self.assertRaises(ReviewConflict):
            self._line(other_before, 'unrelated', 'M0ntage', crop=self.other_crop, author='other')
        reopened = ReviewStore(self.root)
        state = reopened.line(self.other_crop, self.passage)
        self.assertIsNone(state['relationship']['current'])
        self.assertEqual(state['transcription']['current']['text'], 'Montage')
        self.assertEqual(reopened.transcription(self.passage), state['transcription'])
        self.assertEqual(reopened.find_transcriptions('ontAg'),
                         [{'passage_key': self.passage['key'], 'text': 'Montage', 'revision': 1}])
        saved_other = self._line(state, 'unrelated', 'Montage', crop=self.other_crop)
        self.assertEqual(saved_other['transcription']['revision'], 1)
        self.assertEqual(saved_other['relationship']['current']['role'], 'unrelated')
        self.assertEqual(self.store.line(self.crop, self.passage)['relationship']['current']['role'], 'caption')

    def test_raw_prefill_does_not_create_a_correction_and_reversion_is_revisioned(self):
        state = self.store.line(self.crop, self.passage)
        saved = self._line(state, 'heading', self.passage['text'])
        self.assertEqual(saved['transcription']['revision'], 0)
        self.assertEqual(saved['relationship']['current']['role'], 'heading')
        corrected = self._line(saved, 'heading', 'Montage')
        raw = self._line(corrected, 'heading', self.passage['text'])
        self.assertEqual(raw['transcription']['revision'], 2)
        self.assertEqual(raw['transcription']['history'][0]['text'], 'Montage')
        self.assertEqual(self.store.find_transcriptions('M0ntage'), [])

    def test_evidence_changes_keep_history_and_reject_stale_submissions(self):
        state = self.store.line(self.crop, self.passage)
        saved = self._line(state, 'caption', 'Montage')
        changed_crop, changed_line = deepcopy((self.crop, self.passage))
        changed_line['text'] = changed_crop['captions'][0]['text'] = 'New OCR'
        changed = ReviewStore(self.root).line(changed_crop, changed_line)
        for kind in ('relationship', 'transcription'):
            self.assertIsNone(changed[kind]['current'])
            self.assertTrue(changed[kind]['stale'])
            self.assertEqual(changed[kind]['history'], saved[kind]['history'])
        for form in (saved, changed):
            with self.assertRaises(ReviewConflict):
                self._line(form, 'caption', 'New OCR', crop=changed_crop, passage=changed_line)
        match = self.store.match(self.photo, self.crop)
        changed_photo = deepcopy(self.photo)
        changed_photo['payload']['metadata']['access_sha256'] = '1' * 64
        with self.assertRaises(ReviewConflict):
            self._match(match, 'accepted', photo=changed_photo)

    def test_declined_bindings_and_invalid_forms_never_create_a_decision(self):
        state = self.store.line(self.crop, self.passage)
        invalid_crop = deepcopy(self.crop)
        invalid_crop['captions'] = []
        with self.assertRaises(ReviewError):
            self._line(state, 'caption', crop=invalid_crop)
        with self.assertRaises(ReviewError):
            self._line(state, 'foreign role')
        with self.assertRaises(ReviewError):
            self._line(state, 'caption', 'Invalid\x00text')
        self.assertFalse(self.path.exists())

    def test_atomic_save_failure_and_post_replace_retry(self):
        state = self.store.line(self.crop, self.passage)
        with patch('archive_research.web.workbench_reviews.atomic_write', side_effect=OSError('pre-replacement')):
            with self.assertRaisesRegex(OSError, 'pre-replacement'):
                self._line(state, 'caption', 'Montage')
        self.assertFalse(self.path.exists())

        def fail_after_replacement(path, data):
            atomic_write(path, data)
            raise OSError('post-replacement')

        with patch('archive_research.web.workbench_reviews.atomic_write', side_effect=fail_after_replacement):
            with self.assertRaisesRegex(OSError, 'post-replacement'):
                self._line(state, 'caption', 'Montage')
        self.assertEqual(self._line(state, 'caption', 'Montage')['transcription']['revision'], 1)
        self.assertEqual(len(self.path.read_text().splitlines()), 1)

    def test_private_owner_and_corrupt_history_fail_closed(self):
        self.assertIsNone(review_root({}))
        self.assertEqual(review_root({'workbench': {'review_root': str(self.root)}}), self.root)
        with self.assertRaises(ReviewError):
            review_root({'workbench': {'review_root': str(self.root / 'absent')}})
        self.assertFalse((self.root / 'absent').exists())
        state = self.store.match(self.photo, self.crop)
        atomic_write(self.path, b'{corrupt')
        with self.assertRaises(ReviewError):
            self._match(state, 'accepted')
        self.assertEqual(self.path.read_bytes(), b'{corrupt')
