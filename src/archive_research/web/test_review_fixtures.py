"""Shared synthetic source bindings for review and study tests."""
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
