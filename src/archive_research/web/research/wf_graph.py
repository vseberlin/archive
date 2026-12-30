"""Dated WF directory candidates for an isolated, already validated snapshot.

A field value points to observations, never to a unique person or building.
Keep the row between any two fields. Callers must supply the allowed record
and PDF revisions for their current snapshot, including case exclusions.
"""
from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
import json
from math import isfinite
from unicodedata import normalize

FIELDS = ('dept', 'unit', 'person', 'kst', 'phone', 'building', 'floor')


def _term(value):
    # No numeric conversion, fuzzy OCR repair, or collapsing ß into ss.
    return ' '.join(normalize('NFC', value).lower().split())


def plan_revision(plan):
    """Pin the reading and marker coordinates independently of PDF bytes."""
    data = json.dumps(plan, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return sha256(data.encode()).hexdigest()


def edition_plan(row, books, plans):
    """Only an explicit reference into this edition can supply a legend."""
    plan = plans.get(row.get('plan'))
    if not plan or not row.get('building') or plan['page'] != row['plan'] or plan['year'] != row['year']:
        return None
    book = books.get(row['page'].split('/')[0])
    other = books.get(plan['page'].split('/')[0])
    if book and other and book['key'] == other['key'] and plan['sha'] == other['sha256']:
        return plan
    return None


def _page(page, sha, books, verified):
    index, leaf = page.split('/')
    book = books.get(index)
    binding = verified.get(index)
    if not binding or not book or not binding['key'] or not binding['revision']:
        return None
    if any(book[k] != binding[k] for k in ('source', 'sha256', 'pages')):
        return None
    if sha != book['sha256'] or not leaf.isdecimal() or not 1 <= int(leaf) <= book['pages']:
        return None
    return dict(binding, page=page, leaf=int(leaf), document=book['key'], title=book['title'])


def _valid_box(box):
    if len(box) != 4 or not all(isfinite(x) for x in box):
        return False
    x, y, w, h = box
    return 0 <= x < x+w <= 1.00001 and 0 <= y < y+h <= 1.00001


class DirectoryGraph:
    """One indexed observation per current imported directory record."""

    def __init__(self, observations, books, verified, plans, *, plan_revisions):
        self._rows = {}
        self._index = defaultdict(set)
        self._pairs = {}
        self._regions = defaultdict(set)
        self._aliases = defaultdict(set)
        self._copies = {}
        groups = defaultdict(list)
        sides = defaultdict(list)
        by_key = {}
        trusted = {k: p for k, p in plans.items() if plan_revisions.get(k) == plan_revision(p)}
        for record in observations:
            key, revision, row = record['key'], record['revision'], record['row']
            if not key or not revision or type(row['year']) is not int or row['side'] not in ('', 'alt', 'neu'):
                raise ValueError('Missing WF identity, year or comparison side')
            if (not _valid_box(row['box']) or type(row['checked']) is not bool
                    or any(row.get(k) is not None and type(row[k]) is not int
                           for k in ('publication_year', 'effective_year'))):
                raise ValueError('Invalid WF region or reading status')
            page = _page(row['page'], row['sha'], books, verified)
            if not page or page['leaf'] != row['leaf']:
                continue
            region = (page['sha256'], page['leaf'], tuple(row['box']))
            entry = dict(key=key, revision=revision, row=deepcopy(row), source=page, region=region)
            plan = edition_plan(row, books, trusted)
            if plan:
                proof = _page(plan['page'], plan['sha'], books, verified)
                if proof:
                    proof['reading_revision'] = plan_revisions[plan['page']]
                    point = plan['points'].get(row['building'])
                    if point and len(point) == 2 and all(0 <= n <= 1 for n in point):
                        proof['point'] = tuple(point)
                    entry['plan'] = proof
            if key in by_key:
                if entry != by_key[key]:
                    raise ValueError('Conflicting revisions for one WF record')
                continue
            by_key[key] = entry
            sides[region, row['side']].append(entry)
            self._aliases[region].add(key)
        for copies in sides.values():
            # Only a scan-checked reading can supersede an unchecked alternative.
            best = [e for e in copies if e['row']['checked']] or copies
            entry = min(best, key=lambda e: e['key'])
            if any(e['row'] != entry['row'] for e in best):
                raise ValueError('Unresolved readings of one WF observation')
            key, row, region = entry['key'], entry['row'], entry['region']
            self._rows[key] = entry
            self._copies[key] = sorted(best, key=lambda e: e['key'])
            self._regions[region].add(key)
            for field in FIELDS:
                term = _term(row[field])
                if term:
                    self._index[field, term].add(key)
            if row['pair']:
                groups[row['pair']].append(key)
        for members in groups.values():
            if len(members) != 2:
                continue
            left, right = (self._rows[k] for k in members)
            if (left['region'] == right['region'] and left['row']['page'] == right['row']['page']
                    and left['row'].get('effective_year') == right['row'].get('effective_year')
                    and {left['row']['side'], right['row']['side']} == {'alt', 'neu'}):
                self._pairs[members[0]], self._pairs[members[1]] = reversed(members)

    def __len__(self):
        return len(self._rows)

    def _resolve(self, key, current, excluded):
        # The OCR excerpt and note may describe both sides of one printed row.
        region = self._rows[key]['region']
        if not self._aliases[region].isdisjoint(excluded):
            return None
        resolved = {}
        for side in self._regions[region]:
            for item in self._copies[side]:
                source = item['source']
                if (source['sha256'] not in excluded and source['key'] not in excluded
                        and current.get(source['key']) == source['revision']
                        and current.get(item['key']) == item['revision']):
                    resolved[side] = item
                    break
            else:
                return None
        return resolved[key], resolved.get(self._pairs.get(key))

    def _evidence(self, entry, other, current, excluded, year):
        row = entry['row']
        hit = dict(key=entry['key'], revision=entry['revision'], source=entry['source'],
                   observation=row, review='scan-checked' if row['checked'] else 'unchecked')
        plan = entry.get('plan')
        if (plan and plan['key'] not in excluded and plan['sha256'] not in excluded
                and current.get(plan['key']) == plan['revision']):
            hit['plan'] = plan
        effective = row.get('effective_year')
        if other and (effective is None or year is None or year >= effective):
            latest = max(row['year'], other['row']['year'])
            if year is not None and year < latest:
                return deepcopy(hit)
            # A printed comparison is a lead. It never transfers contact or location.
            hit['comparison'] = dict(key=other['key'], revision=other['revision'], side=other['row']['side'],
                                     year=other['row']['year'], kst=other['row']['kst'],
                                     unit=other['row']['unit'], dept=other['row']['dept'],
                                     effective_year=effective, printed_only=effective is None,
                                     checked=row['checked'] and other['row']['checked'])
        return deepcopy(hit)

    def lookup(self, fields, *, current, year=None, prefer=None, excluded=(), limit=40):
        """Intersect typed fields on one row. Keep nearby editions separate from answers."""
        if (not fields or type(limit) is not int or limit < 1
                or year is not None and type(year) is not int):
            raise ValueError('Expected WF fields, an optional edition year and a positive limit')
        def terms(items):
            result = []
            for field, value in items.items():
                if field not in FIELDS or not isinstance(value, str) or not _term(value):
                    raise ValueError('Expected a named WF field and a nonempty string')
                result.append((field, _term(value)))
            return result
        requested = terms(fields)
        support = terms(prefer or {})
        candidates = set.intersection(*(self._index.get(t, set()) for t in requested))
        excluded = frozenset(excluded)
        visible = [pair for k in candidates if (pair := self._resolve(k, current, excluded))]
        def rank(pair):
            item, _ = pair
            row = item['row']
            matches = sum(_term(row[f]) == v for f, v in support)
            return (-matches, not row['checked'], row['year'], row['page'], tuple(row['box']), item['key'])
        chosen = [pair for pair in visible if year is None or pair[0]['row']['year'] == year]
        gap = year is not None and not chosen
        if gap:
            years = {e['row']['year'] for e, _ in visible}
            previous = max((y for y in years if y < year), default=None)
            following = min((y for y in years if y > year), default=None)
            chosen = [pair for pair in visible if pair[0]['row']['year'] in (previous, following)]
        ordered = sorted(chosen, key=rank)
        hits = [self._evidence(e, other, current, excluded, year) for e, other in ordered[:limit]]
        return dict(year=year, matches=[] if gap else hits, nearby=hits if gap else [],
                    truncated=max(0, len(ordered)-limit))
