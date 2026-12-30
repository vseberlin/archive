"""Read the positioned words inside a cited newspaper article on the displayed PDF leaf."""
from collections import defaultdict
import json
from math import isfinite
import os
import re

from archive_research.contracts import require
from archive_research.workbench_inputs import _stat_stamp
from archive_research.evidence_files import open_evidence, verify_evidence
from ..search.historical import wf_same_source

SPACE = 'Displayed CropBox in PDF points, top-left origin, Poppler bbox layout'


def positioned_words(page, root):
    """Resolve and verify the imported source-map selector before reading its words."""
    source, result = page['source'], page['result']
    selector = re.fullmatch(r'/pages/(0|[1-9][0-9]*)', result['selector'])
    require(selector and result['root'] == 'research' and source['root'] == 'holdings'
            and page['coordinate_space'] == SPACE, 'Unbound newspaper page')
    with open_evidence(root, result['path'], 'wf-sender') as fp:
        stamp = verify_evidence(fp, result['sha256'])
        packet = json.load(fp)
        require(_stat_stamp(os.fstat(fp.fileno())) == stamp, 'Newspaper evidence changed during reading')
    mapped = packet['pages'][int(selector[1])]
    require(packet['coordinate_space'] == SPACE and mapped['page_key'] == page['page_key']
            and mapped['pdf_leaf'] == source['page'] and mapped['source_relative_path'] == source['path']
            and mapped['source_sha256'] == source['sha256']
            and mapped['pdf_dimensions_pt'] == page['pdf_dimensions_pt'], 'Wrong newspaper leaf or geometry')
    positioned = mapped['positioned_text']
    words = positioned['native_words']
    require(isinstance(words, list) and len(words) == positioned['word_count'], 'Incomplete positioned text')
    return words


def retained_words(passage, root):
    """Earlier PDF text has normalized regions in a separate verified document."""
    data = passage['payload']
    result, source = data['result'], data['source']
    require(result['selector']=='/words' and result['root']=='research' and
            wf_same_source(source, passage['page']['payload']['source']), 'Wrong text source')
    with open_evidence(root,result['path'],'wf-sender') as fp:
        stamp = verify_evidence(fp,result['sha256'])
        record = json.load(fp)
        require(_stat_stamp(os.fstat(fp.fileno())) == stamp, 'Newspaper evidence changed')
    leaf = record['result']['page']
    require(leaf['source']['path']==source['path'] and leaf['source']['sha256']==source['sha256']
            and leaf['index']==source['page']==result['physical_page'] and leaf['member']==result['source_member']
            and leaf['kind']=='pdf' and leaf['units']=='pdf-points' and leaf['origin']=='top-left'
            and [leaf['width'],leaf['height']]==passage['page']['payload']['pdf_dimensions_pt']
            and record['display_rotation']==0, 'Unbound PDF text')
    words = []
    for w in record['words']:
        r = w['region']
        require(r['units']=='normalized' and r['origin']=='top-left', 'Unsupported PDF coordinates')
        x,y = r['x'],r['y']
        words.append(dict(text=w['text'],box_xyxy=[x,y,x+r['width'],y+r['height']],
                          flow=0,block=0,line=round(y,3)))
    return words


def article_lines(words, box):
    """Select individual words before grouping by the retained flow, block and line."""
    left, top, right, bottom = box
    lines = defaultdict(list)
    for word in words:
        x, y, x2, y2 = word['box_xyxy']
        require(all(isfinite(v) for v in (x, y, x2, y2)) and x <= x2 and y <= y2, 'Invalid word bounds')
        if left <= (x+x2)/2 < right and top <= (y+y2)/2 < bottom:
            lines[word['flow'], word['block'], word['line']].append((x, y, word['text']))
    ordered = sorted(lines.values(), key=lambda row: (min(w[1] for w in row), min(w[0] for w in row)))
    return [' '.join(w[2] for w in sorted(row, key=lambda w: w[0])) for row in ordered]


def article_for_detail(page, case_box, caption_box, root, cache):
    """The documented column spans the case clipping below its printed name line."""
    width, height = page['pdf_dimensions_pt']
    x, y, w, h = case_box
    left, right, bottom = x*width, (x+w)*width, (y+h)*height
    top = caption_box[3]
    require(0 <= left <= caption_box[0] < caption_box[2] <= right <= width
            and 0 <= y*height <= caption_box[1] < top < bottom <= height, 'Caption outside its clipping')
    result = page['result']
    identity = (root, result['sha256'], result['selector'], page['source']['sha256'], page['source']['page'],
                page['page_key'], tuple(page['pdf_dimensions_pt']), page['coordinate_space'], page['source']['path'])
    if identity not in cache:
        cache[identity] = positioned_words(page, root)
    lines = article_lines(cache[identity], (left, top, right, bottom))
    require(lines, 'No positioned words in the article rectangle')
    return {'text': '\n'.join(lines), 'count': len(lines), 'leaf': page['source']['page']}
