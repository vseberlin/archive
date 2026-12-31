"""Private adapter for an already validated isolated read-only workbench restore."""
from collections import Counter, defaultdict
import json
import re

from .graph_population import valid


def digest(value):
    if isinstance(value, str):
        value = value.removeprefix('sha256:') if value.startswith('sha256:') else value
        if re.fullmatch('[a-f0-9]{64}', value):
            return value


def restricted(payload):
    for name in (None, 'source', 'content', 'metadata', 'crop', 'result',
                 'caption_result', 'catalogue', 'related_source'):
        part = payload if name is None else payload.get(name) or {}
        if not isinstance(part, dict):
            return True
        for key in ('access_restriction', 'representation_access_restriction'):
            if part.get(key) and part[key] != 'publication blocked':
                return True
    return False


class Sources:
    def __init__(self, store, *, dismissed=None, copies=None):
        from archive_research.web.research import evidence_search, wf_directory
        from archive_research.web.search import historical
        if not store:
            raise ValueError('Current reading store required')
        self.search = evidence_search
        self.history = historical
        self.year = wf_directory.year_of
        self.store = store
        self.dismissed = dismissed or {}
        self.copies = None
        if copies is not None:
            self.copies = defaultdict(set)
            for key, peers in copies.items():
                if isinstance(peers, str):
                    raise ValueError('Expected a collection of copy keys')
                for peer in peers:
                    self.copies[key].add(peer)
                    self.copies[peer].add(key)
        self.counts = Counter()

    def reject(self, reason):
        self.counts[reason] += 1
        return None

    def stream(self, connection):
        from django.db import connections
        if connection is not connections['workbench'] or not connection.in_atomic_block:
            raise ValueError('Expected workbench transaction')
        with connection.cursor() as check:
            check.execute('SHOW transaction_read_only')
            if check.fetchone() != ('on',):
                raise ValueError('Read-only transaction required')
        corpus = self.search.Corpus(self.store)
        with connection.connection.cursor(name='graph28_sources') as cursor:
            cursor.itersize = 128
            cursor.execute(f"""SELECT unit,kind,record_key,content_sha256,search_text,payload::text
                FROM workbench.record WHERE search_text<>'' AND {self.history.TEXT_FLAG} AND {self.history.TEXT_LINKS}
                AND kind=ANY(%s)""", [sorted(self.history.DOCUMENTS)])
            while batch := cursor.fetchmany(128):
                rows = [dict(unit=u, kind=k, key=key, revision_hash=rev,
                             text=t, payload=json.loads(p)) for u,k,key,rev,t,p in batch]
                yield from self._fields(rows, corpus, lambda row: False)

    def _parents(self, rows):
        from archive_research.web.search import workbench_records
        keys = [r['key'] for r in rows if r['kind']=='passage' and
                self.search.archive_search.catalogue(r['unit']) == 'issue']
        if not keys:
            return {}
        parents = workbench_records._rows('workbench', f"""
            SELECT child.record_key AS key, parent.record_key AS owner,
                   parent.content_sha256 AS revision_hash, parent.payload::text AS payload
            FROM workbench.record child JOIN workbench.record parent
              ON parent.unit=child.unit AND {self.history.wf_parent_sql('child','parent')}
            WHERE child.record_key=ANY(%s) AND child.kind='passage'""", [keys])
        return {r['key']: r for r in parents}

    def _fields(self, rows, corpus, exclude):
        parents = self._parents(rows)
        corpus.passages.clear()
        corpus.photos.clear()
        corpus.prepare(rows)
        for raw in rows:
            self.counts['seen'] += 1
            try:
                field = self._field(raw, corpus, parents, exclude)
            except (KeyError, TypeError, ValueError, AttributeError, IndexError):
                self.reject('invalid_binding')
                continue
            if field:
                self.counts['accepted'] += 1
                yield field

    def _field(self, raw, corpus, parents, exclude):
        search = self.search.archive_search
        unit, kind, key, p = (raw[k] for k in ('unit','kind','key','payload'))
        if (unit not in search.UNIT_FOLDERS or kind not in self.history.TEXT_KINDS
                or not key.startswith(f'{unit}:{kind}:') or restricted(p)
                or not digest(raw['revision_hash'])):
            return self.reject('access_or_revision')
        if exclude(raw):
            return self.reject('excluded')
        category = search.catalogue(unit)
        parent = None
        if category == 'issue':
            if kind != 'passage':
                return self.reject('structure_only')
            parent = parents.get(key)
            result = p.get('result') or {}
            if (not parent or restricted(parent['payload']) or not digest(parent['revision_hash'])
                    or parent['owner'] != f'{unit}:page:' + json.dumps([p['page_key']], ensure_ascii=False)
                    or not self.search.workbench_records._same_source_page(p, parent)
                    or any(not p.get(f) or p[f] != parent['payload'].get(f)
                           for f in ('object_key','coordinate_space','page_key'))
                    or result.get('root') not in ('holdings','research')
                    or not digest(result.get('sha256')) or not result.get('path')
                    or '\\' in result['path'] or any(x in ('.','..','') for x in result['path'].split('/'))):
                return self.reject('parent_or_result')
            if 'box_pdf_pt_xyxy' in p and not self.search.workbench_records._box_percent(
                    p['box_pdf_pt_xyxy'], parent['payload'].get('pdf_dimensions_pt')):
                return self.reject('box')
            if exclude(dict(parent, key=parent['owner'], unit=unit, kind='page')):
                return self.reject('excluded')
        elif category == 'photo' and kind == 'passage':
            owner = p.get('object_key')
            photo = corpus.photo(owner)
            if (not photo or photo['key'] != owner or not search.photo_eligible(photo)
                    or restricted(photo['payload']) or not digest(photo['digest'])):
                return self.reject('photo_owner')
            meta = photo['payload']['metadata']
            source = p['source']
            record = json.dumps([meta['record_key']], ensure_ascii=False)
            if (not meta.get('record_key') or photo['payload'].get('object_key') != owner
                    or owner != f'{unit}:catalogue.objects:' + record
                    or not key.startswith(f'{unit}:passage:' + record[:-1] + ',')
                    or source['path'] != f"units/{search.UNIT_FOLDERS[unit]}/" + meta['master_relative_path']
                    or not digest(source['sha256']) or digest(source['sha256']) != digest(meta['master_sha256'])):
                return self.reject('photo_binding')
            if exclude(dict(photo, unit=unit, kind='catalogue.objects')):
                return self.reject('excluded')
            parent = dict(owner=owner, revision_hash=photo['digest'])
        if kind == 'extract.paddle':
            choices = p['content']['record']['candidates']
            raw = dict(raw, text='\n'.join(c['text'] for c in choices
                       if c.get('text') and not self.search.page_readings.anomaly(c['text'])))
        directory = kind == 'extract.directory_candidate'
        if directory:
            # A proposal is not an ordinary document. Only the graph policy
            # may admit a checked observation separately bound to this reading.
            entry, result = p['content'], p['result']
            if (not entry.get('raw') or not p.get('record_key') or p.get('status') != 'proposal'
                    or p.get('metadata_adopted') is not False or result.get('root') != 'research'
                    or not digest(result.get('sha256')) or not digest(result.get('member_sha256'))
                    or type(result.get('row')) is not int or result['row'] < 1
                    or not result.get('path') or not result.get('member')
                    or any(v in ('', '.', '..') for v in result['path'].split('/'))
                    or '/' in result['member'] or '\\' in result['path'] + result['member']
                    or type(entry['leaf']) is not int or entry['leaf'] < 1
                    or p['source']['root'] != 'holdings' or entry['leaf'] != p['source']['page']
                    or not re.fullmatch(r'[0-9]+/' + str(entry['leaf']), entry['page'])
                    or entry.get('side') or entry.get('pair')
                    or raw['text'] != ' '.join(str(entry[k]) for k in (
                        'year','dept','unit','person','kst','building','floor','phone','raw') if entry.get(k))
                    or entry['sha'] != digest(p['source']['sha256'])):
                return self.reject('directory_binding')
        row = raw if directory else corpus.resolve(raw)
        if not row or row['revision_hash'] != raw['revision_hash'] or row['key'] != key:
            return self.reject('stale')
        src = search.source_of(row)
        meta = p.get('metadata') or {}
        if kind == 'catalogue.objects' and category == 'photo':
            if not search.photo_eligible(row) or not meta.get('master_relative_path'):
                return self.reject('photo')
            src = dict(path=f"units/{search.UNIT_FOLDERS[unit]}/"+meta['master_relative_path'], sha256=meta.get('master_sha256'))
        sha = digest(src.get('sha256'))
        if not sha and digest(p.get('row_sha256')):
            return self.reject('catalogue_row_only')
        if not sha or not src.get('path'):
            return self.reject('locator')
        identity = corpus.identity(row)
        if not identity:
            return self.reject('identity')
        date = meta.get('date_text') if kind == 'catalogue.objects' else None
        year = self.year(p.get('page_key')) if category == 'issue' else None
        if isinstance(date, str) and re.fullmatch('[1-2][0-9]{3}', date):
            year = int(date)
        field = dict(key=key, unit=unit, kind=kind, revision=digest(row['revision_hash']),
                     path=src['path'], source_sha=sha, page=src.get('page'), frame=src.get('frame'),
                     owner=p.get('object_key'), page_key=p.get('page_key'), uid=p.get('uid'), year=year,
                     origin=json.dumps(identity, ensure_ascii=False, sort_keys=True),
                     correction=row.get('correction'), box=p.get('box_pdf_pt_xyxy'),
                     locator=dict(source=src, result=p.get('result'), parent=parent and parent['owner'],
                                  parent_revision=parent and digest(parent['revision_hash'])),
                     field='current_reading' if row.get('correction') else
                           'cleaned_paddle' if kind=='extract.paddle' else 'search_text',
                     text=row['text'], eligible=True, current=True, located=True)
        if directory:
            field['reading'] = {k: entry[k] for k in ('dept', 'building', 'kst', 'year', 'box', 'leaf', 'sha', 'raw')}
        elif 'year' in meta:
            field['metadata_year'] = meta['year']
        return field if valid(field) else self.reject('invalid_field')
