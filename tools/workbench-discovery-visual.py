"""Build the private, image-assisted follow-up to a frozen discovery review.

Run inside the existing guarded workbench Django shell. Only the local
review HTML and its private assignment key are produced. No online model.
"""
import base64
from collections import Counter
import copy
from hashlib import sha256
import json
import os
from pathlib import Path
import random
import runpy
import subprocess
import zipfile

from django.conf import settings
from archive_research.web import article_reading, text_evidence, workbench_media as media
from archive_research.web import workbench_search as search
from archive_research.unit_config import UNIT_FOLDERS

TOOLS = Path(__file__).parent
base = runpy.run_path(str(TOOLS / 'workbench-discovery.py'))
audit = runpy.run_path(str(TOOLS / 'workbench-discovery-cards.py'))
path = base['path']
dump = base['dump']
digest = audit['_digest']
root = settings.MACHINE['source_roots']['archive']
if not __debug__ or not base['REVISED']:
    raise RuntimeError('Requires checked discovery run and enabled assertions')


def frozen():
    with zipfile.ZipFile(path('evidence.zip')) as z:
        manifest = json.loads(z.read('manifest.json'))
        for name in ('audit-key.json', 'topics.json', 'snapshot.json'):
            assert sha256(z.read(name)).hexdigest() == manifest['sha256'][name]
            assert z.read(name) == path(name).read_bytes()
    panel_path, _ = base['R']['checked']('expansion')
    assert sha256(panel_path.read_bytes()).hexdigest() == manifest['fixture_sha256']['expansion']
    with zipfile.ZipFile(panel_path) as z:
        panel = json.loads(z.read('panel.json'))
    raw = (base['ROOT'] / 'archive-workbench-independent-labels-20261210.json').read_bytes()
    assert sha256(raw).hexdigest() == panel['source_hash']
    original = base['read']('audit-key.json')
    audit['score_bound'](original, dict(version=2, binding=original['binding'], answers=[]))
    return (original, {t['id']: t for t in base['read']('topics.json')},
            {q['inventory']: q for q in panel['questions']},
            {r['inventory']: r for r in json.loads(raw)['cases']})


def jpeg(source, unit, *, compact=False):
    """Read the exact access JPEG or render one verified PDF leaf or TIFF frame."""
    name = source['path']
    assert source['root'] == 'holdings'
    with media._open(root, name, 'units/' + UNIT_FOLDERS[unit]) as f:
        stamp = media._verify(f, source['sha256'])
        fd = f.fileno()
        filename = f'/proc/self/fd/{fd}'
        if name.lower().endswith('.pdf'):
            assert type(source['page']) is int and source['page'] > 0
            leaf = str(source['page'])
            command = ['pdftoppm', '-f', leaf, '-l', leaf, '-singlefile', '-cropbox',
                       '-scale-to', '2300' if compact else '3000', '-jpeg', '-jpegopt', 'quality=88', filename]
        else:
            assert name.lower().endswith(('.tif', '.tiff', '.jpg', '.jpeg'))
            image = 'jpeg:' + filename
            if name.lower().endswith(('.tif', '.tiff')):
                assert source['frame'] == 0
                image = 'tiff:' + filename + '[0]'
            hints = ['-define', 'jpeg:size=2400x2400'] if compact and image.startswith('jpeg:') else []
            command = ['/usr/bin/convert', '-limit', 'disk', '0', '-limit', 'memory', '512MiB',
                       *hints, image, '-auto-orient', '-resize', '2200x2200>' if compact else '2600x2600>', '-strip', '-quality', '90', 'jpeg:-']
        content = subprocess.run(command, capture_output=True, check=True, timeout=55, pass_fds=(fd,)).stdout
        assert media._stat_stamp(os.fstat(fd)) == stamp
    assert content.startswith(b'\xff\xd8\xff') and content.endswith(b'\xff\xd9')
    dims = subprocess.run(['/usr/bin/identify', '-ping', '-format', '%w %h', 'jpeg:-'],
                          input=content, capture_output=True, check=True, timeout=12).stdout.split()
    width, height = map(int, dims)
    assert min(width, height) >= 200
    return content, (width, height)


def rect(box):
    assert box
    return [box[k] / 100 for k in ('left', 'top', 'width', 'height')]


def quote_boxes(words, size, row, citation):
    """Use the precise character span, including partial words. No keyword fallback."""
    parts = [(w['text'].strip(), w['box_xyxy']) for w in words if w.get('text', '').strip()]
    if ' '.join(t for t, _ in parts) != row['text'] or citation['correction']:
        return []
    start = citation.get('absolute_start')
    if start is None:
        start = citation['offset'] + citation['text'].index(citation['quote'])
    end = start + len(citation['quote'])
    if row['text'][start:end] != citation['quote']:
        return []
    pos = 0
    marks = []
    for token, box in parts:
        if pos >= end:
            break
        if pos + len(token) > start:
            mark = search._box_percent(box, size)
            if not mark:
                return []
            marks.append(rect(mark))
        pos += len(token) + 1
    return marks


class Views:
    def __init__(self, *, compact=False):
        self.compact = compact
        self.images = {}
        self.files = {}

    def add(self, source, unit, title, *, marks=(), focus=None, size=None, note='', caption=''):
        key = (source['sha256'], source.get('page'), source.get('frame'))
        if key not in self.files:
            content, dimensions = jpeg(source, unit, compact=self.compact)
            asset = sha256(content).hexdigest()
            self.images[asset] = base64.b64encode(content).decode('ascii')
            self.files[key] = (asset, dimensions)
        asset, (width, height) = self.files[key]
        if size:
            assert abs(height * size[0] / size[1] - width) < 4, title
        for x, y, w, h in [*marks, *([focus] if focus else [])]:
            assert 0 <= x < x+w <= 1.00001 and 0 <= y < y+h <= 1.00001
        return dict(asset=asset, title=title, width=width, height=height, marks=list(marks),
                    focus=focus, note=note, caption=caption, source_hash=source['sha256'],
                    leaf=source.get('page'), frame=source.get('frame'))

    def photo(self, key, label=None):
        data = search.get_photo(key)['payload']['metadata']
        name = media._holdings_name(data['access_relative_path'], 'tfa')
        digest = media._sha256(data['access_sha256'])
        if label:
            assert label['inventory'] == data['inventory'] and label['photo_postgres_key'] == key
            assert name == label['photo_access']['path']
            assert digest == media._sha256(label['photo_access']['sha256_verified'])
        caption = data.get('title') or ''
        if label:
            caption = 'Katalog · ' + caption + ' — ' + (label['catalogue_description'] or '')
        return self.add(dict(path=name, sha256=digest, root='holdings'), 'tfa', data['inventory'],
                        note='Archivfoto · Katalogangaben separat prüfen', caption=caption)

    def subject(self, topic, questions, labels):
        views = []
        for inv in topic['cases']:
            q = questions[inv]
            assert q['query'] == topic['query']
            if topic['kind'] == 'photo':
                label = labels[inv]
                views.append(self.photo(q['source'], label))
                crop = search.get_crop(label['crop_postgres_key'])
                page = crop['page']['payload']
                assert page['source'] == label['crop_source'] and page['page_key'] == q['target']
                assert crop['payload']['box_pdf_pt_xyxy'] == label['crop_box_pdf_points']
                box = rect(crop['box_percent'])
                views.append(self.add(page['source'], 'wf-sender', q['target'], marks=[box], focus=box,
                                      size=page['pdf_dimensions_pt'], note='Vergleichsausschnitt zu ' + inv +
                                      ' · Bildähnlichkeit allein belegt keine Identität.'))
                continue
            h = search.get_passage(q['source'])
            page = h['page']['payload']
            assert h['digest'] == q['revision'] and page['page_key'] == q['target']
            assert ' '.join(h['text'].split()) == q['clue']
            options = sorted(h['payload']['metadata']['photo_options'], key=lambda x: x['rank'])
            assert options
            for i, opt in enumerate(options):
                key = search._key('wf-sender', 'region', 'wf-figure', opt['photo_block_id'])
                crop = search.get_crop(key)
                assert crop['page']['key'] == h['page']['key']
                assert h['key'] in {c['key'] for c in crop['captions']}
                uncertain = len(options) > 1
                title = 'Bild ' + str(i+1) if uncertain else 'Zeitungsbild'
                note = 'Mehrere mögliche Fotos zur Bildzeile · Zuordnung offen' if uncertain else 'Bildvorschlag zur markierten Bildzeile'
                views.append(self.add(page['source'], 'wf-sender', title, marks=[rect(h['box_percent'])],
                                      focus=rect(crop['box_percent']), size=page['pdf_dimensions_pt'],
                                      note=q['target'] + ' · ' + note, caption=q['clue']))
        return views

    def evidence(self, ev):
        row = base['ar'].lookup(ev['key'])
        assert row['revision_hash'] == ev['revision'] and row['unit'] == ev['unit']
        p, kind = row['payload'], row['kind']
        source, title = p.get('source'), ev['title']
        size, marks = None, []
        note = 'Seite ohne gesicherte Wortposition · Zitat im Text prüfen'
        if kind == 'catalogue.objects' and row['unit'] == 'tfa':
            return self.photo(row['key'])
        if kind == 'passage':
            h = search.get_passage(row['key'])
            page = h['page']['payload']
            size = page['pdf_dimensions_pt']
            assert p['method'] == 'native-pdf-text' and page['source'] == source
            words = article_reading.positioned_words(page, settings.MACHINE['workbench']['research_root'])
            marks = quote_boxes(words, size, row, ev)
        elif kind == 'extract.native_text':
            size = p['value']['size_points']
            if (p['coordinate_space'] == 'PDF page points, Poppler bbox'
                    and p['value']['pdf_leaf'] == source['page']
                    and text_evidence._pdf_space_matches(row, size)):
                marks = quote_boxes(p['value']['positioned_words'], size, row, ev)
        elif kind.startswith('extract.wf_'):
            page = p['content']['evidence']['page']
            assert page['kind'] == 'pdf' and page['source']['root'] == 'archive'
            source = dict(page['source'], root='holdings', page=page['index'])
            size = [page['width'], page['height']]
            title = Path(source['path']).stem
        elif kind == 'extract.draft_transcript':
            view = p['content']['prepared_view']
            assert all(view['source'][k] == source[k] for k in ('path', 'sha256'))
            if view['kind'] == 'tiff':
                source = dict(source, frame=view['index'])
            else:
                assert view['kind'] == 'pdf' and source['page'] == view['index']
            note = 'Brigadebuch · vorläufige Abschrift am Scan prüfen'
            title = Path(source['path']).stem
        elif kind == 'extract.ocr':
            assert source['page'] == p['content']['page']
        else:
            raise ValueError(kind)
        if marks:
            note = 'Markiert sind die Wörter der zitierten Stelle.'
        if 'page' in source:
            title += ' · PDF-Seite ' + str(source['page'])
        return self.add(source, row['unit'], title, size=size, marks=marks, note=note)



def assemble():
    original, topics, questions, labels = frozen()
    records = copy.deepcopy(list(original['cards'].values()))
    seed = 'visual-' + original['binding']
    rng = random.Random(seed)
    rng.shuffle(records)
    # Balance left/right assignments, without using prior user decisions.
    order = ['ordinary', 'discovery'] * (len(records) // 2)
    rng.shuffle(order)
    views = Views()
    cards, assignments = [], {}
    with base['snapshot']():
        for entry, first in zip(records, order, strict=True):
            c = entry.pop('content')
            t = topics[entry['topic']]
            if entry['left']['arm'] != first:
                for obj in (c, entry):
                    obj['left'], obj['right'] = obj['right'], obj['left']
            c['views'] = views.subject(t, questions, labels)
            c['subject'] = t['query']
            for side in ('left', 'right'):
                item = c[side]
                item['view'] = views.evidence(item['evidence'][0])
            assignments[c['id']] = entry
            cards.append(c)
            print('Checked', len(cards), 'of', len(records), flush=True)
    identity = dict(run=base['RUN'], original=original['binding'], type='visual', version=1)
    _, key = audit['render_bound'](cards, dict(seed=seed, cards=assignments), identity)
    return key, views.images


def render(key, images):
    cards = []
    for token, entry in key['cards'].items():
        c = dict(entry['content'], id=token)
        cards.append(c)
        for view in c['views'] + [c[s]['view'] for s in ('left', 'right')]:
            assert view['asset'] in images
    data = dump(dict(binding=key['binding'], cards=cards, images=images)).replace('<', r'\u003c')
    template = (TOOLS / 'workbench-discovery-visual.html').read_text()
    assert template.count('__PACKET__') == 1
    return template.replace('__PACKET__', data)


def score(key, export):
    if (set(export) != {'version', 'binding', 'answers'} or export['version'] != 3
            or key['run']['type'] != 'visual' or key['run']['run'] != base['RUN']):
        raise ValueError('Expected an image-assisted review')
    clean = copy.deepcopy(export)
    clean['version'] = 2
    missing = Counter()
    for a in clean['answers']:
        for side, label in a.get('facts', {}).items():
            if label == 'I':
                missing[key['cards'][a['id']][side]['arm']] += 1
                a['facts'][side] = '?'
        if a.get('decision') == 'insufficient':
            missing['questions'] += 1
            a['decision'] = 'skip'
    result = audit['score_bound'](key, clean)
    result['counts']['skipped'] -= missing['questions']
    result['insufficient'] = dict(missing)
    return result


def build(verify=False):
    key, images = assemble()
    text = render(key, images)
    for name, value in [('visual.html', text), ('visual-key.json', dump(key))]:
        file = path(name)
        if not verify and not file.exists():
            with file.open('x') as out:
                out.write(value)
        assert not file.stat().st_mode & 0o077 and file.read_text() == value
    print('Verified', len(key['cards']), 'cards and', len(images), 'images')


if __name__ == '__main__':
    os.umask(0o077)
    if os.environ.get('VISUAL_EXPORT'):
        data = json.loads(Path(os.environ['VISUAL_EXPORT']).read_text())
        print(dump(score(base['read']('visual-key.json'), data)))
    else:
        build(os.environ.get('VISUAL_VERIFY') == '1')
