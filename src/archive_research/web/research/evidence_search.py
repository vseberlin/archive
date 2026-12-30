"""Document candidates, current readings and independent sources for research."""
from itertools import islice
import re

from ..history import caption_review
from ..search import archive_search, historical, text_evidence, vocabulary, workbench_records
from . import page_readings

DOCUMENTS = historical.DOCUMENTS


def leaf(hit):
    payload = hit['payload']
    if archive_search.catalogue(hit['unit']) == 'photo' and payload.get('object_key'):
        return payload['object_key']
    if archive_search.catalogue(hit['unit']) == 'issue' and payload.get('page_key'):
        return hit['unit'], payload['page_key']
    return vocabulary._leaf(hit)


def current(hit, store, *, passages=None):
    """Withhold invalidated readings. Use current corrections before quoting or expanding."""
    if not store:
        return hit
    if hit['kind'] in page_readings.KINDS:
        evidence = page_readings.comparison(hit['key'])['evidence']
        state = store.page_reading(evidence)
    elif archive_search.catalogue(hit['unit']) == 'issue' and hit['payload'].get('method') == 'caption':
        passage = (passages.get((hit['key'], hit.get('revision_hash'))) if passages is not None
                   else workbench_records.get_passage(hit['key']))
        if not passage:
            return None
        state = store.transcription(passage)
    else:
        return hit
    if state.get('stale'):
        return None
    saved = caption_review.current(state)
    if saved:
        return dict(hit, text=saved['text'], correction=saved['revision'], original_text=hit['text'])
    return hit


def reserve(offered, identity, key):
    """Count a source once, allowing its chosen row to be rechecked after formatting."""
    return offered.setdefault(identity, key) == key


def located(row):
    """Screen the raw index row and its displayed form against the same locator."""
    if historical.staff_only(row):
        return None
    source = archive_search.source_of(row)
    path = row.get('path') or source.get('path')
    if row['kind'].startswith('extract.') and not path:
        return None
    if row['kind'] == 'catalogue.objects' and row['unit'] == 'tfa' and not archive_search.photo_eligible(row):
        return None
    return dict(row, path=path, page=row.get('page') or source.get('page'))


def _source(row):
    """Collapse scans across units and keep different pages of one PDF separate."""
    payload = row['payload']
    src = archive_search.source_of(row)
    if row['unit'] == 'trafo' and payload.get('related_source_map'):
        src = payload.get('related_source') or src
    if row['unit'] == 'tfa' and row['kind'] == 'catalogue.objects':
        src = dict(sha256=payload['metadata'].get('master_sha256'))
    digest = (src.get('sha256') or '').removeprefix('sha256:')
    if len(digest) == 64:
        return 'bytes', digest, src.get('page'), src.get('frame') or 0
    return leaf(dict(row, path=src.get('path'), page=src.get('page')))


class Corpus:
    """Expose document text only. No link, assertion or old output is a retrieval input."""

    def __init__(self, store, *, unit='', dismissed=None):
        self.dismissed = dismissed or {}
        self.store = store
        self.unit = unit
        self.photos = {}
        self.passages = {}

    def prepare(self, rows):
        """Keep verified bindings only through this lookup, including its final recheck."""
        if not self.store:
            return
        selected = [r for r in rows if r['unit'] == 'wf-sender' and r['kind'] == 'passage'
                    and r['payload'].get('method') == 'caption']
        if selected:
            verified = workbench_records.passage_batch(selected)
            for row in selected:
                self.passages[row['key'], row.get('revision_hash')] = verified.get(row['key'])

    def photo(self, key):
        if key not in self.photos:
            self.photos[key] = workbench_records.get_photo(key)
        return self.photos[key]

    def resolve(self, row):
        if row['kind'] not in DOCUMENTS:
            return None
        if historical.staff_only(row):
            resolver = getattr(self, '_mixed_graph', None)
            return resolver(row) if resolver else None
        if row['kind'] in page_readings.KINDS:
            try:
                source = page_readings.source(row)
            except (ValueError, KeyError, TypeError):
                return None
            if not self.store or not self.store.has_page_reading(row['unit'], source):
                return row
        passages = self.passages if (row['key'], row.get('revision_hash')) in self.passages else None
        return current(row, self.store, passages=passages)

    def identity(self, row):
        key = row['payload'].get('object_key')
        if row['unit'] == 'tfa' and key and (owner := self.photo(key)):
            return _source(dict(owner, unit='tfa', kind='catalogue.objects'))
        return _source(row)

    def policy(self, topic):
        filters, blocked, keys, crops = [], set(), set(), set()
        missing_crop = False
        for seed in topic['seeds']:
            filters.append(archive_search._photo_filter(seed, seed=self.photo(seed)))
            for key in self.dismissed.get(seed, {}):
                keys.add(key)
                if key.startswith('wf-sender:region:'):
                    crop = workbench_records.get_crop(key)
                    if not crop:
                        # The dismissal still binds its key. Without a verified
                        # member digest, skip possible crop copies but keep
                        # independent text and photographs eligible.
                        missing_crop = True
                        continue
                    crops.add(crop['payload']['crop']['member_sha256'])
                elif row := archive_search.lookup(key):
                    blocked.add(self.identity(row))
                    if archive_search.photo_eligible(row):
                        filters.append(archive_search._photo_filter(key, seed=row))

        def exclude(row):
            payload = row['payload']
            if keys.intersection((row['key'], payload.get('prior_record'), payload.get('region_key'),
                                  payload.get('object_key'), payload.get('page_key'))):
                return True
            if missing_crop and (payload.get('crop') or payload.get('region_key')):
                return True
            if crops and (payload.get('crop') or {}).get('member_sha256') in crops:
                return True
            if blocked and self.identity(row) in blocked:
                return True
            if not filters:
                return False
            owner = payload.get('object_key')
            photo = self.photo(owner) if row['unit'] == 'tfa' and owner else None
            return any(test(row) or (photo and test(dict(photo, unit='tfa', kind='catalogue.objects')))
                       for test in filters)
        return exclude

    def _literal_keys(self, form):
        for line in self.store.iter_transcriptions(form):
            yield line['passage_key']
        for page in self.store.iter_page_hits(form):
            yield page['evidence']['key']

    def _correction_keys(self, query, forms):
        """Keep literal corrections first. Unranked AND matches can fill remaining places."""
        literal, additional = {}, {}
        if not self.store:
            return literal, additional
        if forms is not None:
            for form in dict.fromkeys(forms):
                literal.update(dict.fromkeys(self._literal_keys(form)))
            return literal, additional
        for branch in query.split(' OR '):
            code = text_evidence.full_code(branch.strip('"'))
            if code:
                for form in text_evidence.code_forms(code):
                    literal.update(dict.fromkeys(self._literal_keys(form)))
                continue
            terms = [phrase or word for phrase, word in re.findall(r'"([^"]+)"|([^\s"]+)', branch)]
            if not terms:
                continue
            literal.update(dict.fromkeys(self._literal_keys(' '.join(terms))))
            if len(terms) > 1:
                matches = dict.fromkeys(self._literal_keys(terms[0]))
                for term in terms[1:]:
                    if not matches:
                        break
                    found = set(self._literal_keys(term))
                    matches = {key: None for key in matches if key in found}
                additional.update(matches)
        for key in literal:
            additional.pop(key, None)
        return literal, additional

    def _corrections(self, keys, exclude):
        pending = iter(keys)
        while batch := list(islice(pending, 80)):
            records = archive_search.documents(batch)
            self.prepare(records.values())
            for key in batch:
                raw = records.get(key)
                if not raw or (self.unit and raw['unit'] != self.unit):
                    continue
                resolved = self.resolve(raw)
                if resolved and resolved.get('correction') and not exclude(raw):
                    yield raw

    def question_candidates(self, query, *, limit, exclude):
        """Question screening never reads TRAFO word coordinates."""
        return self.search(query, limit=limit, exclude=exclude, _question=True)

    def search(self, query, *, limit, exclude, forms=None, _question=False):
        """Apply one eligibility budget to corrected-only and indexed candidates."""
        self.passages.clear()
        literal, additional = self._correction_keys(query, forms)
        hits = list(islice(self._corrections(literal, exclude), limit))
        if len(hits) == limit:
            return hits
        corrected = {r['key'] for r in hits}

        def skipped(row):
            # A caption already in the index keeps its position among the
            # other readings of its page. Always screen it with current text.
            additional.pop(row['key'], None)
            return (row['kind'] not in DOCUMENTS or row['key'] in corrected
                    or (historical.staff_only(row) and not (_question and getattr(self, '_mixed_graph', None) and self.resolve(row)))
                    or exclude(row))

        scope = (self.unit,) if self.unit else ()
        options = {'prepare': self.prepare} if self.store else {}
        if _question and ' OR ' in query:
            options['defer_readings'] = True
        hits.extend(archive_search.text_hits(query, *scope, limit=limit - len(hits), exclude=skipped, **options))
        if additional and len(hits) < limit:
            hits.extend(islice(self._corrections(additional, exclude), limit - len(hits)))
        return hits
