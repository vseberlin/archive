"""Verify the authored journal boundary with disposable history and no database."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from archive_research.web.history.workbench_reviews import HISTORY_NAME, ReviewConflict, ReviewStore
if __package__:
    from .test_workbench_reviews import _fixtures
else:
    from test_workbench_reviews import _fixtures


class MemoryHistory:
    def __init__(self, data=b''):
        self.data = data

    def read(self):
        return self.data

    def append(self, before, suffix):
        if self.data != before:
            raise ReviewConflict('History changed')
        self.data += suffix


class AuthoredHistoryTest(unittest.TestCase):
    def setUp(self):
        owner = TemporaryDirectory()
        self.addCleanup(owner.cleanup)
        self.root = Path(owner.name)
        self.photo, self.crop, _, _, self.passage = _fixtures()
        self.evidence = {
            'id': 1, 'title': 'Zeitungsfoto', 'question': 'Wer ist abgebildet?',
            'locator': 'PDF-Blatt 2', 'source': 'units/wf-sender/masters/issue.pdf',
        }
        legacy = ReviewStore(self.root)
        match = legacy.match(self.photo, self.crop)
        self.match = legacy.save_match(
            self.photo, self.crop, binding=match['binding'], revision=match['revision'],
            status='accepted', author='first-reviewer',
        )
        self.path = self.root / HISTORY_NAME
        self.legacy_bytes = self.path.read_bytes()
        self.backend = MemoryHistory(self.legacy_bytes)
        self.store = ReviewStore(self.root, backend=self.backend)

    def decision(self, store):
        baseline = store.baseline(self.evidence)
        line = store.line(self.crop, self.passage)
        return {
            'binding': baseline['binding'], 'revision': baseline['revision'],
            'status': 'bearbeitet', 'finding': 'Eine Montagegruppe.',
            'citation': 'WF-Sender, S. 2', 'author': 'reviewer',
            'caption': {
                'crop': self.crop, 'passage': self.passage, 'binding': line['binding'],
                'relationship_revision': line['relationship']['revision'],
                'transcription_revision': line['transcription']['revision'],
                'role': 'caption', 'text': 'Montage',
            },
        }

    def test_combined_save_appends_once_and_is_visible_to_a_second_reviewer(self):
        decision = self.decision(self.store)
        stale = ReviewStore(self.root, backend=self.backend)
        stale_decision = self.decision(stale)
        with patch.object(self.backend, 'append', wraps=self.backend.append) as append:
            saved = self.store.save_baseline(self.evidence, **decision)
            suffix = self.backend.read()[len(self.legacy_bytes):]
            append.assert_called_once_with(self.legacy_bytes, suffix)
            operations = [json.loads(row) for row in suffix.splitlines()]
            self.assertEqual([[record['kind'] for record in operation['records']] for operation in operations],
                             [['baseline'], ['relationship', 'transcription']])

            second = ReviewStore(self.root, backend=self.backend)
            self.assertEqual(second.baseline(self.evidence), saved)
            self.assertEqual(second.match(self.photo, self.crop), self.match)
            line = second.line(self.crop, self.passage)
            self.assertEqual(line['relationship']['current']['role'], 'caption')
            self.assertEqual(line['transcription']['current']['text'], 'Montage')
            with self.assertRaises(ReviewConflict):
                stale.save_baseline(self.evidence, **{**stale_decision, 'author': 'second-reviewer'})
            self.assertEqual(second.save_baseline(self.evidence, **decision), saved)
            self.assertEqual(append.call_count, 1)

        self.assertEqual(self.backend.read(), self.legacy_bytes + suffix)
        self.assertEqual(self.path.read_bytes(), self.legacy_bytes)

    def test_append_failure_leaves_both_journals_unchanged(self):
        decision = self.decision(self.store)
        with patch.object(self.backend, 'append', side_effect=OSError('journal unavailable')) as append:
            with self.assertRaisesRegex(OSError, 'journal unavailable'):
                self.store.save_baseline(self.evidence, **decision)
            append.assert_called_once()
        self.assertEqual(self.backend.read(), self.legacy_bytes)
        self.assertEqual(self.path.read_bytes(), self.legacy_bytes)
        second = ReviewStore(self.root, backend=self.backend)
        self.assertEqual(second.baseline(self.evidence)['revision'], 0)
        line = second.line(self.crop, self.passage)
        self.assertEqual(line['relationship']['revision'], 0)
        self.assertEqual(line['transcription']['revision'], 0)
