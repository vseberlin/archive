import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from archive_research.extract_import import _supplementary_evidence, _text
from archive_research.workbench_inputs import _Research


TRIAL = 'evidence/positioned-extraction-trial-20261116'
OUTPUTS = f'{TRIAL}/outputs'
TFA_PROVISIONAL = 'evidence/tfa-extraction/provisional'


class SupplementaryEvidenceTests(unittest.TestCase):
    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.root = Path(state.name)

    def rows(self, unit, files):
        root = self.root / unit
        checksums = []
        for name, value in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            data = (value if isinstance(value, str) else json.dumps(value)).encode()
            path.write_bytes(data)
            checksums.append(f'{hashlib.sha256(data).hexdigest()}  {name}\n')
        (root / 'SHA256SUMS').write_text(''.join(checksums))
        return list(_supplementary_evidence(unit, _Research(self.root, unit)))

    def test_repeated_tokens_are_preserved(self):
        self.assertEqual(_text({'words': [{'text': 'Werk'}, {'text': 'Werk'}]}), 'Werk Werk')

    def test_wf_keeps_only_installed_named_results_and_page_xml(self):
        prediction = {'pages': [{'id': 'WFS-1957-33-p01', 'caption': 'Werk'}]}
        xml = """<PcGts xmlns="http://schema.primaresearch.org/PAGE/gts/pagecontent/2019-07-15">
            <Page imageFilename="eval-dev-WF-6.png">
                <TextRegion><TextEquiv><Unicode>Werk Werk</Unicode></TextEquiv>
                  <TextLine><TextEquiv><Unicode>Werk Werk</Unicode></TextEquiv>
                    <Word><TextEquiv><Unicode>Werk</Unicode></TextEquiv></Word>
                    <Word><TextEquiv index="1"><Unicode>Alternative</Unicode></TextEquiv>
                          <TextEquiv index="0"><Unicode>Werk</Unicode></TextEquiv></Word>
                  </TextLine>
                </TextRegion>
            </Page></PcGts>"""
        named = f'{OUTPUTS}/wf-heldout-predictions-20261126.json'
        page = f'{OUTPUTS}/WF-6--ocr-dcde3577c0b3.ocr.page.xml'
        rows = self.rows('wf-sender', {
            named: prediction,
            page: xml,
            f'{TRIAL}/inputs/wf-heldout-predictions-20261126.json': prediction,
            f'{OUTPUTS}/wf-heldout-commitment-20261126.json': {'sha256': 'x'},
            f'{OUTPUTS}/newspaper-layout-first-run-20261119.json': {'attempts': []},
            f'{OUTPUTS}/result-{"f" * 64}.json': {'content': 'transport'},
        })
        by_kind = {row.kind: row for row in rows}
        self.assertEqual(len(rows), 2)
        self.assertEqual(by_kind['extract.specialist_evidence'].payload['result']['path'], f'wf-sender/{named}')
        result = by_kind['extract.positioned_xml']
        self.assertEqual(result.search_text, 'Werk Werk')
        self.assertEqual(result.payload['image_reference'], 'eval-dev-WF-6.png')
        self.assertEqual(result.payload['reference_status'], 'machine_reading')

    def test_tfa_retains_source_bound_results_and_skips_digest_aliases(self):
        result = {'format': 'archive-research-result-1',
                  'page': {'source': {'root': 'archive', 'path': 'units/tfa/masters/TFA-1.tif'}}}
        diagram = {'inventory': 'TFA-1', 'master_sha256': 'a' * 64, 'transcription': 'TFA'}
        rows = self.rows('tfa', {
            f'{OUTPUTS}/evidence-{"a" * 64}.json': {'result': result},
            f'{OUTPUTS}/{"b" * 64}.json': {'result': result},
            f'{OUTPUTS}/{"c" * 64}.json': {'result': result, 'words': [{'text': 'Werk'}]},
            f'{OUTPUTS}/{"d" * 64}.json': {'result': {'format': result['format'], 'page': {}}},
            f'{TFA_PROVISIONAL}/finish-ocr-20261205-diagram-check.json': diagram,
            f'{TFA_PROVISIONAL}/unattended-20261205-context-attempts.jsonl': 'already projected',
            f'{TFA_PROVISIONAL}/diag10-20261205-gpu-receipt.json': {'pod_id': 'x'},
        })
        self.assertEqual(len(rows), 3)
        self.assertEqual({row.search_text for row in rows}, {'', 'Werk', 'TFA'})
        context = next(row for row in rows if row.kind == 'extract.specialist_evidence')
        self.assertEqual(context.payload['content'], diagram)
        self.assertEqual(context.payload['result']['sha256'], hashlib.sha256(json.dumps(diagram).encode()).hexdigest())
