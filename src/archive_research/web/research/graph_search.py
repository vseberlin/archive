"""Private, request-scoped G1 leads. All hits still come from canonical retrieval."""
import hashlib
import logging
from collections import defaultdict

from django.db import connections

from . import directory_evidence, evidence_search, question_search as q
from ..search import archive_search, historical

LOG = logging.getLogger(__name__)


def identity(row):
    return row['unit'], row['kind'], row['key']


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def matches(mention, row):
    return (identity(mention) == identity(row) and mention['revision'] == row['revision_hash']
            and (mention['field'] in ('search_text', 'current_reading', 'cleaned_paddle')
                 or (mention['field']=='evidence' and historical.staff_only(row)
                     and row['payload'].get('citations') == [dict(mention['citation'],text=row['text'])]))
            and (mention.get('correction') or '') == (row.get('correction') or '')
            and mention['text_hash'] == digest(row['text'])
            and row['text'][mention['start']:mention['end']] == mention['label'])


def copy_key(row):
    payload = row['payload']
    return dict(key=row['key'], owner=payload.get('object_key'), uid=payload.get('uid'),
                page_key=payload.get('page_key'), path=row.get('path'),
                source_sha=archive_search.source_of(row).get('sha256'))


class DirectoryLookup:
    """A bounded indexed lookup. The next clue comes from one accepted row."""

    def __init__(self, provider, clue, parent=None):
        self.provider = provider
        self.clue = clue
        self.parent = parent
        self.offered = {}

    def search(self, expression, *, limit, exclude):
        provider = self.provider
        selected = []
        with connections['workbench'].cursor() as cur:
            for facts in provider.graph.directory_batches(cur, self.clue):
                keys = self.candidates(facts)
                rows = archive_search.documents(keys)
                provider.corpus.prepare(rows.values())
                for key in keys:
                    if key in rows and not exclude(rows[key]):
                        if len(selected) == limit:
                            provider.truncated += 1
                            LOG.info('G1 directory kept %d eligible records, additional matches truncated', limit)
                            return selected
                        selected.append(rows[key])
                self.offered = {row['key']: self.offered[row['key']] for row in selected}
        return selected

    def candidates(self, facts):
        batch = {}
        for proof, citation, field in facts:
            if self.parent:
                span = directory_evidence.report_span(field, (citation['start'], citation['end']),
                                                      self.parent['observation'])
                if not span:
                    continue
            else:
                span = (citation['start'], citation['end'])
            batch.setdefault(field['key'], (proof, field, span))
        self.offered.update(batch)
        if self.parent:
            return list(batch)
        return directory_evidence.starts(self.clue, [f for _, f, _ in batch.values()],
                                         self.provider.exclusions)

    def identity(self, row, leaf):
        if self.parent:
            return leaf
        field = self.offered[row['key']][1]
        return directory_evidence.region(field)

    def bind(self, row, leaf):
        provider = self.provider
        proof, field, (start, end) = self.offered[row['key']]
        source = archive_search.source_of(row)
        if (not provider.eligible(row, region=None if self.parent else leaf)
                or field['revision'] != row['revision_hash']
                or field['text'] != row['text'] or (field.get('correction') or '') != (row.get('correction') or '')
                or field['path'] != row['path'] or field['page'] != row['page']
                or field['source_sha'] != (source.get('sha256') or '').removeprefix('sha256:')):
            return
        with connections['workbench'].cursor() as cur:
            if not provider.current(cur, self.clue, row['key'], proof):
                return
            if self.parent and not provider.current_start(cur, self.parent):
                return
        # Show a bounded local excerpt. The link is a lead, never a location claim.
        stop = row['text'].find('\n', end)
        scope = (start, min(end+160, len(row['text']) if stop < 0 else stop))
        evidence = q._evidence(row, leaf, scope, (start, end))
        citation = dict(page=field['page'], sha256=field['source_sha'], year=field['year'],
                        proof=proof, site=field['site'])
        if not self.parent:
            reading = field['directory']
            evidence['observation'] = {k:reading[k] for k in ('dept','kst','building','box','checked')}
        return dict(evidence, citation=citation)


class ApprovedLinks:
    """Follow approved links whose target need not repeat the question.

    Runs after every other route and fills only the remaining shared budget.
    The parent passage still has to contain the reviewed source occurrence.
    """
    linked = True

    def __init__(self, provider):
        self.provider = provider

    def __call__(self, parent):
        return self.provider(parent)

    def bound(self, parents, hop, limit):
        return self.provider.bound(parents, hop, limit, linked=True)

    def search(self, parents):
        """Fetch the reviewed targets themselves. Text search could not find them."""
        def fetch(expression, *, limit, exclude):
            keys = list(dict.fromkeys(p['binding']['target']['key'] for p in parents))
            rows = archive_search.documents(keys)
            self.provider.corpus.prepare(rows.values())
            return [rows[key] for key in keys if key in rows and not exclude(rows[key])][:limit]
        return fetch


class GraphSearch:
    def __init__(self, graph, corpus, topic, names, exclude, publish):
        self.graph = graph
        self.corpus = corpus
        self.query = topic['query']
        self.seeds = set(topic['seeds'])
        self.exclusions = self.seeds | {key for seed in self.seeds for key in corpus.dismissed.get(seed, {})}
        self.strong, self.words = q.question_terms(topic['query'], names)
        if not self.strong and not self.words:
            self.words = [topic['query']]
        self.exclude = exclude
        self.publish = publish
        self.seen = {}
        self.regions = {}
        self.offered = {}
        self.truncated = 0

    def current(self, cursor, clue, key, proof):
        for token, _, field in self.graph.directory_facts(cursor, clue, key):
            if token == proof:
                # A different reading of this very box may live in a different
                # building or code bucket. Withhold contested regions entirely.
                return ('directory' not in field or not self.graph.has_directory_fact(
                    cursor, directory_evidence.region(field), other_than=key))
        return False

    def current_start(self, cursor, parent):
        row = self.seen.get(parent['key'])
        return (row and not self.exclude(row) and not self.excluded_copy(row)
                and self.current(cursor, directory_evidence.question(self.query), row['key'],
                                 parent['citation']['proof']))

    def directory_lookup(self, parent=None):
        clue = directory_evidence.question(self.query)
        if clue and hasattr(self.graph, 'directory_facts'):
            if parent:
                citation = parent['citation']
                clue = ('report', parent['observation']['kst'], citation['year'], citation['site'])
            with connections['workbench'].cursor() as cur:
                if self.graph.has_directory_fact(cur, clue):
                    return DirectoryLookup(self, clue, parent)

    def check_directory(self, batch):
        """Do not publish partial paths if a decision changed during a lookup."""
        with connections['workbench'].cursor() as cur:
            for step in batch:
                root = step['path'][0]
                if not self.current_start(cur, root):
                    raise ValueError('Directory observation changed')
                if step['hop'] == 2:
                    lookup = self.directory_lookup(root)
                    end = step['path'][-1]
                    row = self.seen[end['key']]
                    if (not lookup or self.exclude(row) or self.excluded_copy(row)
                            or self.graph.copied(copy_key(self.seen[root['key']]), copy_key(row)) is not False
                            or not self.current(cur, lookup.clue, end['key'], end['citation']['proof'])):
                        raise ValueError('Directory report changed')

    def pinned_excerpt(self, row):
        if row['key'] in self.mixed_targets:
            return self.graph.resolve_mixed(row)

    def is_mixed(self, row):
        return row and historical.staff_only(row) and getattr(self.corpus, '_mixed_graph', None) is not None

    def remember(self, row, evidence):
        # Listed without the asked year, a page is context. A link may still reach it.
        if q.as_asked(evidence):
            self.seen[row['key']] = row
        if 'observation' in evidence:
            self.regions[row['key']] = evidence['source']
        if self.publish:
            self.publish(row, evidence)

    def eligible(self, row, *, region=None):
        if not row or self.corpus.unit and row['unit'] != self.corpus.unit:
            return False
        p = row['payload']
        if self.seeds.intersection((row['key'], p.get('object_key'), p.get('page_key'),
                                    p.get('region_key'), p.get('prior_record'))):
            return False
        leaf = self.corpus.identity(row)
        if leaf in self.seeds or self.exclude(row):
            return False
        target = copy_key(row)
        if self.excluded_copy(row):
            return False
        for previous in self.seen.values():
            earlier = self.regions.get(previous['key'])
            if (region and earlier and tuple(earlier[1:3]) == region[1:3]
                    and tuple(earlier[3]) != region[3] and previous['unit'] == row['unit']
                    and self.graph.copied(dict(key=previous['key']), dict(key=row['key'])) is False):
                continue  # Different checked boxes on one page, never independent reports.
            if leaf == self.corpus.identity(previous) or self.graph.copied(copy_key(previous), target) is not False:
                return False
        return True

    def excluded_copy(self, row):
        target = copy_key(row)
        return any(self.graph.copied(dict(key=key),target) is not False for key in self.exclusions)

    def __call__(self, parent):
        row = self.seen.get(parent['key'])
        if not row or self.exclude(row) or self.excluded_copy(row):
            return
        with connections['workbench'].cursor() as cur:
            pairs = list(self.graph.pairs(cur, identity(row)))
        if not pairs:
            return
        keys = sorted({dst['key'] for _, _, dst in pairs})
        current = {}
        for start in range(0, len(keys), 128):
            rows = archive_search.documents(keys[start:start+128])
            self.corpus.prepare(rows.values())
            for key, raw in rows.items():
                resolved = (self.graph.resolve_mixed(raw) if self.is_mixed(raw)
                            else self.corpus.resolve(raw))
                target = resolved if self.is_mixed(resolved) else resolved and evidence_search.located(resolved)
                if self.eligible(target):
                    current[key] = target
        # Choose lookup slots in source order, independent of physical SQL row order.
        pairs.sort(key=lambda pair: (pair[1]['start'], pair[1]['end'], pair[1]['type'],
                                     pair[2]['key'], pair[2]['start'], pair[0]['token']))
        for edge, src, dst in pairs:
            other = current.get(dst['key'])
            if not other or not matches(src, row) or not matches(dst, other):
                continue
            if not parent['scope_span'][0] <= src['start'] < src['end'] <= parent['scope_span'][1]:
                continue
            if not q._pattern(src['label']).fullmatch(dst['label']):
                continue
            token = edge['token']
            # Keep full bindings local. Only the exact checked occurrence enters the trace.
            self.offered[(token, row['key'])] = (src, dst, other)
            yield dict(role='graph', phrase=src['label'], span=[src['start'],src['end']],
                       target=dict(key=dst['key'], revision=dst['revision'], correction=dst.get('correction') or '',
                                   span=[dst['start'],dst['end']], quote=dst['label'], link=token))

    def bound(self, parents, hop, limit, *, linked=False):
        """One limit across all witnesses to a lookup. Keep each complete parent separately."""
        by_source = defaultdict(list)
        order = {}
        for parent in parents:
            if any(p['key'] not in self.seen or 'directory' in p for p in parent['path']):
                continue
            binding = parent['binding']
            target = binding['target']
            src, dst, row = self.offered[target['link'],parent['path'][-1]['key']]
            if not self.eligible(row):
                continue
            lead = binding['phrase']
            strong, words = ([], []) if linked else (self.strong, self.words)
            if not linked and parent['anchor'] != self.query:
                strong, words = [parent['anchor']], []
            for scope, match in q.scopes(row['text'], strong, words, lead, row=row):
                if list(match) != target['span']:
                    continue
                context = parent['context']
                terms = q._shared_context(row['text'][slice(*scope)], lead, strong, words)
                if context is not None and not q._supported(context & terms, strong, words):
                    continue
                leaf = self.corpus.identity(row)
                by_source[leaf].append(parent)
                # Select neighbours only. The shared ranked lookup still orders search results.
                score = (-len(terms & context) if context else 0, dst['key'], dst['start'], target['link'])
                order[leaf] = min(order.get(leaf, score), score)
                break
        picked = sorted(by_source, key=order.get)
        if len(picked) > limit:
            self.truncated += len(picked) - limit
            LOG.info('G1 hop %d eligible %d kept %d truncated %d', hop, len(picked), limit, len(picked)-limit)
        return [p for leaf in picked[:limit] for p in by_source[leaf]]

    def check(self, parent, row):
        """Recheck the path at acceptance, including prior verified hops and ordinary descendants."""
        if not self.eligible(row):
            return False
        if any(p['key'] not in self.seen or 'directory' in p for p in parent['path']):
            return False
        path = [self.seen[p['key']] for p in parent['path']] + [row]
        with connections['workbench'].cursor() as cur:
            for a, b, binding in zip(path[:-1], path[1:], [*parent['links'], parent['binding']], strict=True):
                if self.exclude(a) or self.exclude(b) or self.excluded_copy(a) or self.excluded_copy(b):
                    return False
                target = binding.get('target')
                if target:
                    token = target['link']
                    if not any(edge['token'] == token and matches(src,a) and matches(dst,b)
                               for edge,src,dst in self.graph.pairs(cur,identity(a))):
                        return False
                else:
                    # An ordinary text step on a graph path must also have a current analysis grant.
                    for current in (a,b):
                        records = self.graph._records(cur,'(unit,kind,record_key)=(%s,%s,%s)',identity(current))
                        if not any(f['text'] == current['text'] and f['revision'] == current['revision_hash']
                                   and (f.get('correction') or '') == (current.get('correction') or '')
                                   for record in records for f in self.graph.fields(record)):
                            return False
        return True
