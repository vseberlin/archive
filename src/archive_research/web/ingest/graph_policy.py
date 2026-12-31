"""Private G1 policy bound to independently supplied current decisions.

A catalogue record never supplies its own decision. Inputs belong to the
offline caller. Replace the policy on a new copy audit, or changed input set.
"""
from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
from itertools import combinations
from django.db import connections
import json
import re

from archive_research.unit_config import UNITS
from archive_research.workbench_inputs import mixed_permitted
from ..research import directory_evidence, evidence_search
from ..search import historical
from .import_graph import ImportGraph, _digest, _open
from .graph_sources import Sources

STAFF = 'internal_research'
ANALYSIS = 'automated_analysis'
PUBLIC = 'public_export'


def sha(value):
    return isinstance(value, str) and bool(re.fullmatch('[a-f0-9]{64}', value))


def canonical_key(token):
    return isinstance(token, str) and token.startswith('review:') and sha(token[7:])


def staff_rules(approval, applied, *, approval_digest):
    """Read the scoped staff ledger without converting it to graph grants."""
    scope = dict(environment='offline_sandbox', purpose=STAFF, fields=['title','inventory'],
                 actions=['search','inspect','cite'], audience='authorised_staff')
    if (not sha(approval_digest) or applied['approval_sha256'] != approval_digest
            or approval['version'] != applied['version'] or not approval['reviewer']
            or not approval['reason'] or _digest(applied['grants']) != applied['binding_digest']):
        raise ValueError('Stale staff ledger')
    rules = {}
    for item in approval['decisions']:
        key = item['rule_id']
        if not sha(key) or key in rules or item['scope'] != scope or item['decision'] != 'approve':
            raise ValueError('Invalid staff scope')
        rules[key] = item['matched']
    bound = {}
    for item in applied['grants']:
        key = item['unit'], item['identity']
        if key in bound or item['rule_id'] not in rules or not sha(item['revision']):
            raise ValueError('Invalid or ambiguous staff grant')
        rules[item['rule_id']] -= 1
        bound[key] = dict(item, purpose=STAFF, fields=list(scope['fields']))
    if any(rules.values()):
        raise ValueError('Incomplete staff ledger')
    return bound


def copy_policy(audit):
    """Only confirmed copy families are transitive. Conflicts block one pair."""
    registry=defaultdict(set)
    for family in audit['families']:
        for left,right in combinations(family,2):
            registry[left].add(right)
            registry[right].add(left)
    families={}
    for key in registry:
        if key in families:
            continue
        found={key}
        pending=[key]
        while pending:
            for peer in registry[pending.pop()]:
                if peer not in found:
                    found.add(peer)
                    pending.append(peer)
        for member in found:
            families[member]=found
    conflicts={frozenset(pair) for family in audit['excluded'] for pair in combinations(family,2)}
    def copied(left,right):
        def keys(m):
            return {m[k] for k in ('page_key','owner','key','uid') if m.get(k)}
        return any(b in families.get(a,{a}) or frozenset((a,b)) in conflicts
                   for a in keys(left) for b in keys(right))
    return families,copied





def sha_text(text):
    return sha256(text.encode()).hexdigest()


def master(field):
    """Canonical source binding, including the selected parent when one exists."""
    loc = field['locator']
    return dict(unit=field['unit'], path=field['path'], sha256=field['source_sha'],
                parent=loc.get('parent'), parent_revision=loc.get('parent_revision'))


def field_binding(field):
    return _digest({k:field.get(k) for k in ('unit','key','revision','field','correction',
                                            'text','locator','source_sha','path','box')})


class GraphPolicy:
    @classmethod
    def from_receipts(cls, *, data, expected, masters, grants, reviews, mixed, held, contexts=None):
        """Read previously authenticated private ledgers. No source content is opened."""
        if set(data) != {'approval','applied','copies'} or set(data)!=set(expected):
            raise ValueError('Missing policy inputs')
        for k,raw in data.items():
            if sha256(raw).hexdigest()!=expected[k]:
                raise ValueError('Unexpected policy input')
        staff=staff_rules(json.loads(data['approval']),json.loads(data['applied']),
                          approval_digest=expected['approval'])
        return cls(masters=masters, grants=grants, reviews=reviews, mixed=mixed, held=held,
                   copies=json.loads(data['copies']), staff_ledger=staff, contexts=contexts)

    def __init__(self, *, masters, grants, reviews, copies, mixed, held, staff_ledger, contexts=None):
        # Authoritative current maps, deliberately separate from the imported payload.
        self.masters, self.grants, self.reviews = masters, grants, reviews
        self.held, self.mixed = held, mixed
        self.contexts = {} if contexts is None else contexts
        self.staff_ledger = _digest(sorted(staff_ledger.items()))
        self.staff_rules = frozenset(g['rule_id'] for g in staff_ledger.values())
        if not isinstance(copies,dict) or not isinstance(held,(set,frozenset)):
            raise ValueError('Missing copy or exclusion policy')
        for category in ('families','excluded'):
            if not isinstance(copies.get(category),list) or any(
                    not isinstance(group,list) or len(set(group)) < 2 or
                    not all(isinstance(k,str) and k.strip() for k in group) for group in copies[category]):
                raise ValueError('Invalid copy audit')
        holds = copies.get('held',[])
        if not isinstance(holds,list) or not all(isinstance(k,str) and k.strip() for k in holds):
            raise ValueError('Invalid copy holds')
        self.audit_holds = frozenset(holds)
        self.audit = _digest(copies)
        self.families, self.alias = copy_policy(copies)

    def snapshot(self):
        return _digest(dict(permissions=sorted(self.grants.items()), masters=sorted(self.masters.items()),
                            reviews=sorted(self.reviews.items()), copies=self.audit, held=sorted(self.held),
                            staff_ledger=self.staff_ledger,
                            **({'contexts': sorted(self.contexts.items())} if self.contexts else {}),
                            mixed=sorted((key,row.payload) for key,row in self.mixed.items())))

    def copied(self, a, b):
        if not a.get('key') or not b.get('key'):
            return True
        return (any(a.get(k) and a[k] == b.get(k) for k in ('path','source_sha','origin'))
                or self.alias(a,b))

    def blocked(self, row):
        keys = [row['key'], row.get('owner'), row.get('page_key'), row.get('uid'),
                (row.get('locator') or {}).get('parent')]
        return any(key in self.held or key in self.audit_holds
                   or self.held.intersection(self.families.get(key,()))
                   or self.audit_holds.intersection(self.families.get(key,()))
                   for key in keys if key)

    def reviewed(self, token):
        if token not in self.reviews:
            return 'pending'
        judgment = self.reviews[token]
        if (isinstance(judgment,dict) and judgment.get('pair') == token and canonical_key(token)
                and isinstance(judgment.get('reviewer'),str) and judgment['reviewer'].strip()
                and judgment.get('decision') == 'same'
                # An opaque earlier key could be a veto under a rotated grant.
                and all(map(canonical_key, self.reviews))):
            return 'verified'
        return 'withheld'

    def grant(self, unit, key, purpose, revision):
        spec = UNITS.get(unit)
        g = self.grants.get((unit,key,purpose))
        if (not spec or not isinstance(g,dict) or not sha(revision) or not sha(g.get('rule_id'))
                or (g.get('unit'),g.get('folder'),g.get('key'),g.get('purpose'),g.get('revision'))
                != (unit,spec.folder,key,purpose,revision) or g.get('decision') != 'allowed'
                or not isinstance(g.get('fields'),list) or not g['fields']
                or not isinstance(g.get('reviewer'),str) or not g['reviewer'].strip()
                or g['rule_id'] in self.staff_rules
                or not sha(g.get('evidence_sha256')) or self.blocked(dict(key=key))):
            return None
        return g

    def permits(self, field):
        if self.blocked(field) or self.masters.get((field['unit'],field['key'])) != master(field):
            return
        binding = field_binding(field)
        grants = []
        for purpose in (STAFF, ANALYSIS):
            g = self.grant(field['unit'],field['key'],purpose,field['revision'])
            if not g or field['field'] not in g['fields'] or g.get('binding') != binding:
                return
            grants.append(g)
        allowed = dict(field, purpose=ANALYSIS, decision='allowed', rule_id=grants[1]['rule_id'],
                       staff_rule=grants[0]['rule_id'], decisions=_digest(grants))
        # Only the independently verified map can identify a report or checked row.
        allowed.pop('site', None)
        allowed.pop('directory', None)
        # The record revision already covers this copy of the source year.
        allowed.pop('metadata_year', None)
        context = self.contexts.get(binding)
        if not isinstance(context, dict) or context.get('decisions') != allowed['decisions']:
            return allowed
        site, year = context.get('site'), context.get('year')
        if (not isinstance(site, str) or not site.strip() or type(year) is not int
                or not 1000 <= year <= 2999 or field.get('year') not in (None, year)
                or str(field.get('metadata_year', year)) != str(year)):
            return allowed
        if 'directory' in context:
            candidate = dict(allowed, site=site, year=year, directory=context['directory'])
            if (sha(field['source_sha']) and field['path'].lower().endswith('.pdf')
                    and any(directory_evidence.occurrences(candidate))):
                return candidate
            return allowed
        return dict(allowed, site=site, year=year)

    def mixed_grant(self, row, purpose, field):
        source = row.payload['source']
        if (self.mixed.get((row.unit,row.key)) != row or
                self.masters.get((row.unit,row.key)) != source):
            return
        g = self.grant(row.unit,row.key,purpose,row.payload['source_revision'])
        if g and mixed_permitted(row,g,purpose,field):
            return g

    def public_metadata(self, row):
        # Never pass a source, private citation, transcript or graph path through.
        return {k:row.payload['metadata'][k] for k in ('title','inventory')
                if self.mixed_grant(row,PUBLIC,k)}

    def mixed_fields(self, raw):
        unit, key = raw['unit'], raw['key']
        row = self.mixed.get((unit,key))
        if not row or (row.unit,row.key) != (unit,key):
            return
        staff = self.mixed_grant(row,STAFF,'evidence')
        analysis = self.mixed_grant(row,ANALYSIS,'evidence')
        if not staff or not analysis:
            return
        for part in row.payload['evidence']:
            loc = {k:v for k,v in part.items() if k not in ('source','text')}
            src = part['source']
            yield dict(unit=unit,kind=raw['kind'],key=key,revision=raw['revision_hash'],
                       field='evidence',text=part['text'],origin=src['sha256'],source_sha=src['sha256'],
                       path=src['path'],citation=loc,page=loc.get('page'),purpose=ANALYSIS,
                       rule_id=analysis['rule_id'],decision='allowed',decisions=_digest([staff,analysis]),
                       eligible=True,current=True,located=True,mixed=(row,analysis,staff))

    def __call__(self, corpus):
        return BoundGraph(self, corpus.store)


class BoundGraph(ImportGraph):
    """Batch current source checks on the canonical workbench connection."""
    def __init__(self, policy, store):
        self.policy = policy
        self.sources = Sources(store)
        self.corpus = evidence_search.Corpus(store)
        self.current = {}
        super().__init__(resolve=self.resolve_field, copied=policy.copied, reviewed=policy.reviewed)

    def convert_reviews(self, cursor, identities):
        """Rekey a detached ledger against the original bound facts before renewal.

        Supply at least one endpoint per decision. Never infer a decision from
        visibility, which would discard refusals and currently screened pairs.
        """
        ledger = deepcopy(self.policy.reviews)
        if not ledger:
            return {}
        targets = {}
        # Reconstruct the intermediate proof shape only during conversion.
        # Normal traversal must never accept an obsolete stored proof.
        source = _ReviewConversion(self.policy, self.corpus.store)
        for identity in sorted(set(map(tuple, identities))):
            for token, left, right, *_ in source._proof_pairs(cursor, identity):
                earlier = _digest(sorted((left, right)))
                for key in (earlier, token[7:], token):
                    if key in ledger and targets.setdefault(key, token) != token:
                        raise ValueError('Ambiguous review binding')
        if targets.keys() != ledger.keys():
            raise ValueError('Unmatched review binding')
        converted = {}
        for key in sorted(ledger):
            item = ledger[key]
            token = targets[key]
            if token in converted:
                raise ValueError('Multiple decisions for one review binding')
            if not isinstance(item, dict) or item.get('pair') != key:
                raise ValueError('Invalid review binding')
            converted[token] = dict(item, pair=token)
        return converted

    def _records(self, cursor, sql, args=()):
        if cursor.db.alias != 'workbench':
            raise ValueError('Expected the active workbench transaction')
        rows = super()._records(cursor, sql, args)
        raw = []
        for unit,kind,key,revision,text,serialized,eligible in rows:
            if (not eligible or (unit,key) not in self.policy.masters or
                    not all(self.policy.grant(unit,key,p,revision) for p in (STAFF,ANALYSIS))):
                continue
            row = dict(unit=unit,kind=kind,key=key,revision_hash=revision,text=text,payload=json.loads(serialized))
            if not historical.staff_only(row) and _open(row['payload']):
                raw.append(row)
        self.current = {f['key']:f for f in self.sources._fields(raw,self.corpus,self.policy.blocked)} if raw else {}
        return rows

    def verified_text(self, field, raw):
        if super().verified_text(field, raw):
            return True
        # The resolver reloaded a current journal correction or cleaned Paddle
        # reading. Only the exact separately approved field can replace raw OCR.
        return (field['field'] in ('current_reading','cleaned_paddle')
                and (field['field'] != 'current_reading' or bool(field.get('correction')))
                and raw['key'] in self.current and self.policy.permits(self.current[raw['key']]) == field)

    def resolve_mixed(self, raw):
        """One independently verified excerpt. Reject ambiguous multi-citation rows."""
        if not historical.staff_only(raw) or len(raw['payload'].get('citations',())) != 1:
            return
        identity = raw['unit'], raw['kind'], raw['key']
        with connections['workbench'].cursor() as cur:
            for _,src,_ in self.pairs(cur, identity):
                part = raw['payload']['citations'][0]
                if (src['revision']==raw['revision_hash'] and src['field']=='evidence'
                        and src['citation']=={k:v for k,v in part.items() if k!='text'}
                        and src['text_hash']==sha_text(part['text'])):
                    return dict(raw,text=part['text'],page=part.get('page'),graph_citation=src['citation'])

    def resolve_field(self, raw):
        if historical.staff_only(raw):
            yield from self.policy.mixed_fields(raw)
            return
        field = self.current.get(raw['key'])
        if field and field['revision'] == raw['revision_hash']:
            allowed = self.policy.permits(field)
            if allowed:
                yield allowed


class _ReviewConversion(BoundGraph):
    """Match the exact year-bearing mention once used by the directory pilot."""

    def _facts(self, record):
        for bucket, proof, citation, mention in super()._facts(record):
            yield bucket, proof, citation, mention
            field = self.current.get(record[2], {})
            if 'type' in mention and 'metadata_year' in field:
                previous = dict(mention, metadata_year=field['metadata_year'])
                yield bucket, _digest(previous), citation, previous
