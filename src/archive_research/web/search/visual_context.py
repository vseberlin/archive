"""Text leads for a bounded set of visual neighbors, using exact source bindings."""
from collections import defaultdict
import json
import re

from django.http import Http404

from archive_research.workbench_inputs import InputIntegrityError, _key
from ..research import wf_directory
from ..links import _url
from .workbench_records import _rows


# Descriptions and OCR contain recurring editorial and archival vocabulary. A
# single matching word (including a surname) is never sufficient for a lead.
_COMMON = frozenset('''
aufnahme aufnahmen abbildung abbildungen abgebildet bildunterschrift fotografie
fotografien photograph photographien arbeit arbeiter arbeiterin arbeiterinnen
mitarbeiter mitarbeiterinnen betrieb betriebe kollege kollegen kollegin kolleginnen
genosse genossen genossin arbeitsplatz zusammen gemeinsam verschiedene weitere
unbekannt unbekannte unbekannter unbekannten vermutlich möglicherweise
industrie industriell produktion produktionsbetrieb fabrik fabrikgebäude gebäude
berliner berlin-ost fernsehelektronik werkleitung abteilung bereich leitung
veranstaltung feierlichkeit ausstellung zeitungsseite zeitung ausschnitt
archiv archive photo photograph picture unknown description dokumentation
ansicht innenansicht außenansicht vordergrund hintergrund personen personengruppe
'''.split()) | {name.casefold() for name in wf_directory.GIVEN}


def _reference(row):
    p = row['payload']
    if row['unit'] == 'tfa' and p.get('image_role') == 'photo' and row.get('target_revision'):
        return p.get('object_key')
    if row['unit'] == 'wf-sender' and p.get('image_role') == 'newspaper-crop' and row.get('target_revision'):
        return p.get('region_key')
    if row['unit'] == 'trafo' and p.get('view_key', '').startswith('trafo:extract.region:'):
        # The producer pairs the vision packet with a page packet. Use its
        # exact key, and subsequently verify the physical source and leaf.
        try:
            packet, region = json.loads(p['view_key'].split(':', 2)[2])
            match = re.fullmatch(r'g-(p[0-9]+)-[0-9]+', region)
            if match and packet.endswith('-vision.zip'):
                return _key('trafo', 'extract.ocr', packet.removesuffix('-vision.zip') + '-pages.zip', match[1])
        except (ValueError, TypeError, AttributeError):
            pass
    return None


def _lookup(keys):
    groups = defaultdict(list)
    for key in sorted(set(keys) - {None}):
        unit, kind, _ = key.split(':', 2)
        groups[unit, kind].append(key)
    records = {}
    for (unit, kind), group in groups.items():
        records.update((row['key'], row) for row in _rows('workbench', """
            SELECT record_key AS key, payload::text, search_text AS text, content_sha256 AS digest
            FROM workbench.record WHERE unit=%s AND kind=%s AND record_key=ANY(%s)
        """, [unit, kind, group]))
    return records


def _same_source(a, b):
    return (a.get('root') == b.get('root') == 'holdings' and bool(a.get('sha256'))
            and bool(a.get('path')) and all(a.get(k) == b.get(k) for k in ('path', 'sha256', 'page')))


def _caption_keys(row):
    p = row['payload']
    # Ambiguous caption assignments are excluded from corroboration. Even the
    # one remaining caption is still a machine-proposed text association.
    captions = p.get('caption_candidates', [])
    if p.get('method') == 'wf-figure' and len(captions) == 1 and p.get('page_key'):
        return [_key('wf-sender', 'passage', 'caption', p['page_key'], captions[0])]
    return []


def _evidence(row, target, captions):
    """Return the record, its source kind label and the text suitable for matching."""
    if not target:
        return None
    p = target['payload']
    if row['unit'] in ('tfa', 'wf-sender') and row.get('target_revision') != target['digest']:
        return None
    if row['unit'] == 'tfa':
        meta = p.get('metadata') or {}
        # Creator, inventory, collection and tags can be shared across many
        # unrelated photographs. Use the actual descriptive catalogue fields.
        text = '\n'.join(str(meta[k]) for k in ('title', 'description') if meta.get(k))
        return target, 'Katalog', text
    if row['unit'] == 'wf-sender':
        if not _same_source(row['payload'].get('source', {}), p.get('source', {})):
            return None
        for key in _caption_keys(target):
            caption = captions.get(key)
            if (caption and caption['payload'].get('method') == 'caption'
                    and caption['payload'].get('source') == p.get('source')
                    and caption['payload'].get('page_key') == p['page_key']):
                return caption, 'Bildunterschrift (Vorschlag)', caption['text']
    if row['unit'] == 'trafo':
        src = row['payload'].get('source', {})
        if src.get('page') is not None and _same_source(src, p.get('source', {})):
            return target, 'OCR derselben Seite', target['text']
    return None


def _words(text):
    return {w.casefold(): w for w in wf_directory.tokens(wf_directory.CREDIT.sub(' ', text))
            if len(w) >= 8 and w.casefold() not in _COMMON}


def _names(text, names):
    return {name.casefold(): name for name in wf_directory.external_names(text, '', names)
            if wf_directory.tokens(name)[0] in wf_directory.GIVEN}


def corroborate(seed, rows):
    """Add optional text evidence to existing visual hits without searching outward."""
    seed_ref = _reference(seed)
    if not seed_ref or not rows:
        return
    refs = [_reference(row) for row in rows]
    targets = _lookup([seed_ref, *refs])
    captions = _lookup([key for target in targets.values() for key in _caption_keys(target)])
    start = _evidence(seed, targets.get(seed_ref), captions)
    if not start or not start[2].strip():
        return
    evidence = [_evidence(row, targets.get(ref), captions) for row, ref in zip(rows, refs, strict=True)]
    if not any(item and item[2].strip() for item in evidence):
        return

    directory = None
    names = {}
    try:
        snapshot = wf_directory.snapshot()
        if snapshot:
            names = snapshot[1]
            # Bind the directory only when there is a shared complete name.
            shared = _names(start[2], names)
            if shared and any(item and shared.keys() & _names(item[2], names).keys() for item in evidence):
                directory = wf_directory.Directory(*snapshot)
    except (Http404, KeyError, OSError, ValueError, TypeError, InputIntegrityError):
        pass

    start_words = _words(start[2])
    start_names = _names(start[2], names) if directory else {}
    for row, item in zip(rows, evidence, strict=True):
        if not item or item[0]['key'] == start[0]['key']:
            continue
        record, label, content = item
        source_label = f'{start[1]} / {label}'
        common_names = start_names.keys() & _names(content, names).keys() if directory else set()
        for name in sorted(common_names):
            display = start_names[name]
            try:
                group = directory.group(display)
                matched = next((entry for entry in (group or {}).get('rows', [])
                                if wf_directory.initial(entry['person']) == display[0].lower()
                                or entry['person'].casefold() == name), None)
            except (Http404, KeyError, OSError, ValueError, TypeError):
                continue
            if matched:
                row['context_reason'] = f'{source_label}: „{display}“ in beiden Texten · WF-Verzeichniseintrag als Hinweis'
                row['context_url'] = matched['url']
                break
        else:
            # The words must occur in both independently bound sources. Avoid
            # treating a surname as a thematic keyword if it is in the index.
            words = _words(content)
            overlap = sorted((start_words.keys() & words.keys()) - names.keys(), key=lambda w: (-len(w), w))
            if len(overlap) >= 2:
                terms = ', '.join(f'„{words[w]}“' for w in overlap[:3])
                row['context_reason'] = f'{source_label}: gemeinsame Begriffe {terms} (Hinweis)'
                row['context_url'] = _url('archive_research', item=record['key'])
