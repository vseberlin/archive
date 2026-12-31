"""Transactional G1 evidence index. A candidate is never an access decision.

The caller supplies current, independently verified field bindings (including
analysis permission), a copy check and exact reviewed pair decisions. These
are dependencies of the private importer, never read from a record's text.
One indexed occurrence per citation avoids storing N squared ordered pairs.
"""
from hashlib import sha256
import json
import re
from math import isfinite

from archive_research.web.research import directory_evidence, question_search, wf_directory
from archive_research.web.search import historical
from archive_research.workbench_inputs import _key
from .graph_population import project, screen, valid

def _digest(obj):
    return sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False,
                             separators=(',', ':')).encode()).hexdigest()


# What a reviewer compared. Permissions, added context and other properties stay
# out, since every use rechecks them. The record revision covers its own payload.
REVIEWED = ('unit', 'kind', 'key', 'revision', 'correction', 'field', 'type', 'match', 'label',
            'start', 'end', 'text_hash', 'source_sha', 'path', 'page', 'frame', 'box', 'citation',
            'locator', 'context', 'authored_id')
DATED = ('Person', 'Brigade', 'Abteilung')  # screen() compares years for these.


def review_token(a, b):
    """Identify one judgment by its two occurrences, independent of current grants."""
    def evidence(mention):
        fields = REVIEWED + (('year',) if mention['type'] in DATED else ())
        return _digest({k: mention.get(k) for k in fields})
    return _digest(['review', sorted((evidence(a), evidence(b)))])


def _open(payload):
    for name in (None, 'source', 'content', 'metadata', 'crop', 'result',
                 'caption_result', 'catalogue', 'related_source'):
        part = payload if name is None else payload.get(name, {})
        if not isinstance(part, dict) or part.get('accession_hold_reason'):
            return False
        if any(part.get(key) not in (None, '', 'publication blocked') for key in historical.RESTRICTIONS):
            return False
    return True


def _safe_locator(field):
    selector=field.get('citation') or {}
    if not isinstance(selector,dict) or set(selector) not in (set(),{'page'},{'stream','start_ms','end_ms'}):
        return False
    if any(type(n) is not int or n<0 for n in selector.values()):
        return False
    if selector.get('page',1)<1 or selector.get('end_ms',1)<=selector.get('start_ms',0):
        return False
    if any(field.get(k) is not None and type(field[k]) is not int for k in ('page','frame','year')):
        return False
    box=field.get('box')
    return box is None or (isinstance(box,(tuple,list)) and len(box)==4 and
                           all(type(n) in (float,int) and isfinite(n) for n in box))


class ImportGraph:
    def __init__(self, *, resolve, copied, reviewed):
        # resolve(record) returns an iterable of current, analysis-cleared fields.
        # reviewed(pair_digest) must recheck the independent review for each use.
        if not all(callable(f) for f in (resolve, copied, reviewed)):
            raise ValueError('Missing graph checks')
        self.resolve, self.copied, self.reviewed = resolve, copied, reviewed

    def begin(self, cursor):
        cursor.execute("SELECT to_regclass('workbench.graph_fact')")
        initial = cursor.fetchone()[0] is None
        if initial:
            cursor.execute("""CREATE TABLE workbench.graph_fact (
                unit text NOT NULL, kind text NOT NULL, record_key text NOT NULL,
                revision text NOT NULL, bucket text NOT NULL, proof text NOT NULL,
                citation jsonb NOT NULL,
                PRIMARY KEY(unit,kind,record_key,proof))""")
            cursor.execute("""CREATE INDEX graph_by_reference ON workbench.graph_fact
                            (bucket,unit,kind,record_key)""")
            cursor.execute("""CREATE TABLE workbench.graph_dependency (
                unit text NOT NULL, parent text NOT NULL, kind text NOT NULL,
                record_key text NOT NULL, PRIMARY KEY(unit,parent,kind,record_key))""")
            cursor.execute("CREATE INDEX graph_by_child ON workbench.graph_dependency(unit,kind,record_key)")
        cursor.execute("""CREATE TEMP TABLE graph_delta (
            unit text, kind text, record_key text, PRIMARY KEY(unit,kind,record_key)) ON COMMIT DROP""")
        if initial:
            # First enabling on an existing projection needs a single backfill.
            cursor.execute("""CREATE TEMP TABLE graph_initial ON COMMIT DROP AS
                SELECT unit,kind,record_key FROM workbench.record WHERE kind=ANY(%s)""",
                [sorted(historical.TEXT_KINDS)])

    def rebind(self,cursor,identities):
        """Apply verified decision changes without importing any source again."""
        if not cursor.db.in_atomic_block:
            raise ValueError('Graph changes require the import transaction')
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('iss_archive_workbench_import'))")
        self.begin(cursor)
        keys=set(identities)
        if keys:
            cursor.executemany("INSERT INTO graph_delta VALUES (%s,%s,%s)",sorted(keys))
        return self.finish(cursor,len(keys))

    def verified_text(self, field, raw):
        return field['text'] in raw['text']

    def fields(self, record):
        unit, kind, key, revision, text, serialized, eligible = record
        if not (eligible and key.startswith(f'{unit}:{kind}:') and re.fullmatch(historical.SHA,revision)):
            return
        payload = json.loads(serialized)
        raw = dict(unit=unit,kind=kind,key=key,revision_hash=revision,text=text,payload=payload)
        if not _open(payload):
            return
        for field in self.resolve(raw):
            if (not valid(field) or not _safe_locator(field) or (field['unit'],field.get('kind'),field['key'],field['revision'])
                != (unit,kind,key,revision) or field.get('purpose')!='automated_analysis'
                or field.get('decision')!='allowed' or not re.fullmatch(historical.SHA,field.get('rule_id') or '')
                or not re.fullmatch(historical.SHA,field.get('source_sha') or '')
                or not self.verified_text(field, raw)):
                continue
            if historical.staff_only(raw):
                # Grant belongs to the underlying mixed source, distinct from the staff projection.
                from archive_research.workbench_inputs import mixed_permitted
                from .postgres_projection import _staff_pairs
                authorized = field.get('mixed')
                if not authorized:
                    continue
                row, grant, staff = authorized
                if (row.key!=key or row.unit!=unit or grant.get('rule_id')!=field['rule_id']
                    or not mixed_permitted(row,grant,'automated_analysis',field['field'])):
                    continue
                projected = list(_staff_pairs(unit,[row],{(unit,key):staff}))
                if not projected or (projected[0].payload,projected[0].search_text)!=(payload,text):
                    continue
                if (row.payload['source']['sha256'],row.payload['source']['path'])!=(field['source_sha'],field['path']):
                    continue
                if field['field']=='evidence':
                    if (not mixed_permitted(row,staff,'internal_research','evidence')
                        or dict(field.get('citation') or {},text=field['text']) not in payload.get('citations',[])):
                        continue
                    parts = row.payload['evidence']
                    if not any(part['text']==field['text'] and part['source']['sha256']==field['source_sha']
                               and part['source']['path']==field['path']
                               and {k:v for k,v in part.items() if k not in ('source','text')}==field.get('citation')
                               for part in parts):
                        continue
                elif field['field'] not in ('title','inventory') or payload['metadata'][field['field']]!=field['text']:
                    continue
                field = {k:v for k,v in field.items() if k!='mixed'}
            yield field

    def _facts(self, record):
        for field in self.fields(record):
            for clue, span in directory_evidence.occurrences(field):
                citation = dict(relation=clue[0], page=field['page'], year=field['year'],
                                source_sha=field['source_sha'], start=span[0], end=span[1])
                yield _digest(['directory', clue]), _digest([field, clue, span]), citation, field
            if field['kind'] == 'extract.directory_candidate':
                continue  # Never project names or terms from a joined proposal.
            for mention in project(field,given=wf_directory.GIVEN,group_terms=question_search._group_terms,
                                   code_leads=question_search.code_leads):
                if mention['reason']!='candidate':
                    continue
                # No private paths, raw text, titles or excerpts in the derived index.
                citation={k:mention[k] for k in ('type','field','start','end','year','page','frame',
                    'citation','box','source_sha','text_hash','rule_id') if k in mention}
                yield _digest([mention['type'],mention['match']]),_digest(mention),citation,mention

    @staticmethod
    def _records(cursor, sql, args=()):
        # Keep the canonical access predicate on one unambiguous record alias.
        cursor.execute(f"""SELECT unit,kind,record_key,content_sha256,search_text,payload::text,
                   ({historical.TEXT_FLAG} AND {historical.TEXT_LINKS})
                   FROM workbench.record WHERE kind=ANY(%s) AND ({sql})""",
                   [sorted(historical.TEXT_KINDS),*args])
        return cursor.fetchall()

    def finish(self,cursor,expected):
        cursor.execute('SELECT count(*) FROM pg_temp.graph_delta')
        if cursor.fetchone()[0]!=expected:
            raise ValueError('Import delta mismatch')
        cursor.execute("SELECT to_regclass('pg_temp.graph_initial')")
        first=cursor.fetchone()[0] is not None
        if first:
            cursor.execute('INSERT INTO graph_delta SELECT * FROM graph_initial ON CONFLICT DO NOTHING')
            cursor.execute('DROP TABLE pg_temp.graph_initial')
        # A changed or withdrawn parent invalidates its dependent facts even if
        # the child bytes did not change. Remember missing parents for later imports.
        cursor.execute("""INSERT INTO graph_delta SELECT d.unit,d.kind,d.record_key
            FROM workbench.graph_dependency d JOIN graph_delta p
            ON p.unit=d.unit AND p.record_key=d.parent ON CONFLICT DO NOTHING""")
        # A catalogue selection can arrive after, change independently of, or
        # disappear before the readings of that file. Include both old and new bindings.
        cursor.execute("""WITH sources AS (
             SELECT f.unit,f.parent FROM workbench.graph_dependency f
               JOIN graph_delta d USING(unit,kind,record_key)
               WHERE d.kind='extract.catalogue_record' AND starts_with(f.parent,'source:')
             UNION
             SELECT r.unit,'source:'||(payload#>>'{source,sha256}') FROM workbench.record r
               JOIN graph_delta d USING(unit,kind,record_key) WHERE d.kind='extract.catalogue_record')
             INSERT INTO graph_delta SELECT d.unit,d.kind,d.record_key FROM sources
               JOIN workbench.graph_dependency d USING(unit,parent) ON CONFLICT DO NOTHING""")
        for table in ('graph_dependency','graph_fact'):
            cursor.execute(f"""DELETE FROM workbench.{table} f USING graph_delta d
                 WHERE (f.unit,f.kind,f.record_key)=(d.unit,d.kind,d.record_key)""")
        removed=cursor.rowcount
        last=None
        checked=written=0
        while True:
            cursor.execute("""SELECT unit,kind,record_key FROM graph_delta
                WHERE kind=ANY(%s) AND (%s::boolean OR (unit,kind,record_key)>(%s,%s,%s))
                ORDER BY unit,kind,record_key LIMIT 256""",
                [sorted(historical.TEXT_KINDS),last is None,*(last or ('','',''))])
            batch=cursor.fetchall()
            if not batch:
                break
            last=batch[-1]
            rows=self._records(cursor,"(unit,kind,record_key) IN (SELECT * FROM unnest(%s::text[],%s::text[],%s::text[]))",
                               [list(x) for x in zip(*batch)])
            facts=[]
            deps=[]
            for record in rows:
                u,k,key,rev,text,payload,_=record
                checked+=1
                data=json.loads(payload)
                source=(data.get('source') or {}).get('sha256')
                if k.startswith('extract.') and isinstance(source,str) and re.fullmatch(historical.SHA,source):
                    deps.append((u,'source:'+source,k,key))
                if k=='passage':
                    if data.get('page_key'):
                        deps.append((u,_key(u,'page',data['page_key']),k,key))
                    if data.get('object_key'):
                        deps.append((u,data['object_key'],k,key))
                if 'source_revision' in data:
                    deps.append((u,_key(u,'permission.staff_metadata',key),k,key))
                for bucket,proof,citation,_ in self._facts(record):
                    facts.append((u,k,key,rev,bucket,proof,json.dumps(citation,allow_nan=False)))
            if deps:
                cursor.executemany('INSERT INTO workbench.graph_dependency VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING',deps)
            if facts:
                cursor.executemany('INSERT INTO workbench.graph_fact VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb)',facts)
            written+=len(facts)
        cursor.execute('DROP TABLE pg_temp.graph_delta')
        return dict(initial=first,checked=checked,removed=removed,written=written)

    def _current(self, cursor):
        """Rehydrate eligible occurrences in batches. A stored digest alone grants nothing."""
        wanted = {}
        for bucket,u,k,key,proof in cursor.fetchall():
            wanted.setdefault((u,k,key),set()).add((bucket,proof))
        current = {}
        keys = sorted(wanted)
        for start in range(0,len(keys),128):
            batch = keys[start:start+128]
            rows = self._records(cursor,
                "(unit,kind,record_key) IN (SELECT * FROM unnest(%s::text[],%s::text[],%s::text[]))",
                [list(x) for x in zip(*batch)])
            for record in rows:
                ident = tuple(record[:3])
                for bucket,proof,citation,m in self._facts(record):
                    if (bucket,proof) in wanted[ident]:
                        current.setdefault(bucket,{}).setdefault(ident,[]).append((proof,citation,m))
        return current

    def has_directory_fact(self, cursor, clue, *, other_than=None):
        cursor.execute("""SELECT 1 FROM workbench.graph_fact WHERE bucket=%s"""
                       + (" AND record_key<>%s" if other_than else "") + " LIMIT 1",
                       [_digest(['directory', clue])] + ([other_than] if other_than else []))
        return cursor.fetchone() is not None

    def directory_batches(self, cursor, clue, key=None):
        """Page by record, so even many denied hits cannot hide a valid later match."""
        bucket = _digest(['directory', clue])
        last = None
        while True:
            if key:
                cursor.execute("""SELECT bucket,unit,kind,record_key,proof FROM workbench.graph_fact
                                  WHERE bucket=%s AND record_key=%s""", [bucket,key])
            else:
                cursor.execute("""SELECT DISTINCT unit,kind,record_key FROM workbench.graph_fact
                    WHERE bucket=%s AND (unit,kind,record_key)>(%s,%s,%s)
                    ORDER BY unit,kind,record_key LIMIT 128""", [bucket, *(last or ('','',''))])
                ids = cursor.fetchall()
                if not ids:
                    return
                last = ids[-1]
                cursor.execute("""SELECT bucket,unit,kind,record_key,proof FROM workbench.graph_fact
                    WHERE bucket=%s AND record_key=ANY(%s)""", [bucket, [i[2] for i in ids]])
            group = self._current(cursor).get(bucket, {})
            yield [record for ident in sorted(group) for record in
                   sorted(group[ident], key=lambda record: (record[1]['start'], record[0]))]
            if key or len(ids) < 128:
                return

    def directory_facts(self, cursor, clue, key=None):
        for batch in self.directory_batches(cursor, clue, key):
            yield from batch

    def pairs(self, cursor, identity, *, review=False):
        cursor.execute("""SELECT b.bucket,b.unit,b.kind,b.record_key,b.proof
            FROM (SELECT DISTINCT bucket FROM workbench.graph_fact
                  WHERE (unit,kind,record_key)=(%s,%s,%s) AND NOT (citation ? 'relation')) a
            JOIN workbench.graph_fact b USING(bucket)""",identity)
        for bucket,group in self._current(cursor).items():
            conflict = len({m['authored_id'] for values in group.values()
                            for _,_,m in values if m.get('authored_id')}) > 1
            for left,lc,a in group.get(tuple(identity),()):
                for ident,values in group.items():
                    if ident==tuple(identity):
                        continue
                    for right,rc,b in values:
                        token = review_token(a,b)
                        # Earlier approvals used both complete proofs, grants
                        # included. A match still proves unchanged evidence.
                        earlier = _digest(sorted((left,right)))
                        found = [self.reviewed(token),self.reviewed(earlier)]
                        status = ('verified' if 'verified' in found and set(found) <= {'verified','pending'}
                                  else 'pending' if set(found) == {'pending'} else 'withheld')
                        if status!='verified' and not (review and status=='pending'):
                            continue
                        if screen(a,b,group_size=len(group),collision=conflict,
                                  copied=self.copied(a,b) is not False,verified=status=='verified')!='candidate':
                            continue
                        edge = dict(token=token,source=list(identity),target=list(ident),
                            source_revision=a['revision'],target_revision=b['revision'],source_citation=lc,
                            target_citation=rc,status=status)
                        if found == ['pending','verified']:
                            # Reissue this review under token before renewing a grant.
                            edge['earlier_token'] = earlier
                        yield edge,a,b

    def neighbours(self,cursor,identity,*,review=False):
        result = {edge['token']:edge for edge,_,_ in self.pairs(cursor,identity,review=review)}
        return [result[t] for t in sorted(result)]
