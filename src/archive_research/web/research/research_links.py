"""Show research links on the evidence that supplied them, never on a saved decision."""
import re

from django.conf import settings
from django.http import Http404

from archive_research.unit_config import UNITS
from . import description_leads, wf_directory
from ..links import _media_url, _url


def reviewed_cases():
    if not settings.PROJECT.get('reviewed_discovery'):
        return []
    from ..ui.reviewed_discovery import load_report
    try:
        return load_report()['cases']
    except Http404:
        return []


def _case_link(case):
    return dict(title='Historischer Suchfall · ' + case['case'] + ' · ' + (case['subject'] or case['page']),
                url=_url('reviewed_discovery', case=case['case']))


def _words(text):
    return ' '.join(text.lower().split())


def case_links(cases, key, text):
    """An issue, or another photo printed on the same page, is insufficient."""
    if not key:
        return []
    links = []
    for case in cases:
        crop = case['crop'] == key
        excerpt = any(o['key'] == key and _words(o['text']) in _words(text)
                      for o in case['offers'])
        if crop or excerpt:
            links.append(_case_link(case))
    return links


def _citation(text):
    if not re.search(r'\b[HW]F-Sender\b', text, re.I):
        return None
    page = description_leads._page(text)
    if page:
        phrase = re.sub(r'(?<=Sender)[“”"»]', '', page['phrase'])
        scan = (_media_url('passage-page', page['key'], page['revision'])
                if page.get('revision') else '')
        return dict(title='Seitenverweis · ' + phrase, url=page['url'], scan=scan)


def attach(target, cases, key, text):
    links = case_links(cases, key, text)
    if key and not key.startswith('wf-sender:'):
        page = _citation(text)
        if page:
            links.append(page)
    if links:
        target['research_links'] = links


def research(context):
    cases = reviewed_cases()
    query = context.get('q', '')
    if query and context.get('unit', '') in ('', 'wf-sender'):
        # A question link is navigation to the reviewed example, not a match
        # on any unrelated record that happens to share a surname.
        term = _words(query)
        context['research_links'] = [
            _case_link(c) for c in cases if term in
            {_words(s) for s in [*c['probes'], *c['subject'].split(' · ')]}
        ]
    cited = []
    for hit in (*context.get('hits', ()), *context.get('related', ()), context.get('record')):
        if hit and hit.get('snippet'):
            attach(hit, cases, hit['key'], hit['snippet'])
            if hit.get('kind') == 'extract.catalogue_record' and hit.get('research_links'):
                cited.append(hit)
    if cited:
        from ..search import archive_search
        from ..ui import workbench_catalogue
        archive_search.finding_files(cited)
        for hit in cited:
            previews = workbench_catalogue._references(hit)['previews']
            if len(previews) == 1:
                hit['citation_photo'] = previews[0]


def _directory():
    try:
        data = wf_directory.snapshot()
        return wf_directory.Directory(*data) if data else None
    except (Http404, KeyError, OSError, TypeError, ValueError):
        return None


def temporary(case):
    """Use only the excerpts selected by the existing bounded photo search."""
    directory = _directory()
    cases = reviewed_cases()
    for reading in case.get('readings', ()):
        if not reading.get('key'):
            continue
        text = reading['text'][:640]
        attach(reading, cases, reading['key'], text)
        if directory:
            unit = reading['key'].partition(':')[0]
            if unit != 'archiv-wf':
                directory.attach(reading, text, '', wf_directory.source_issue(reading), unit=unit)
    for group in [*case['groups'], case.get('follow')]:
        if not group:
            continue
        for hit in group['hits']:
            attach(hit, cases, hit['key'], hit['excerpt'])
            if directory:
                directory.attach_hit(hit, hit['matched'])


def study(items):
    """Return small GET-only links for cards and pinned sources in the photo study."""
    if not items:
        return
    cases = reviewed_cases()
    directory = _directory()
    for item in items:
        if item.get('stale'):
            continue
        key = item['id']
        query = item.get('query', '')
        unit = key.partition(':')[0]
        if unit not in UNITS:
            continue
        # A crop may contain several automatic caption candidates. Never join
        # these texts into a name or treat them as one corrected caption.
        if item.get('crop'):
            lines = item.get('captionLines', [dict(text=item.get('reviewed', ''), unchecked=False)])
            sources = [line['text'] for line in lines if not line['unchecked']] or ['']
        else:
            sources = [item.get('snippet') or item.get('text', '')[:640]]
        links = case_links(cases, key, sources[0])
        # Use the bound catalogue title. OCR on the image may be stale.
        sources.extend(r['text'][:640] for r in item.get('ocr', ()) if r['input'] == 'title')
        for sample in sources:
            if unit != 'wf-sender':
                citation = _citation(sample)
                if citation:
                    links.append(citation)
            if not directory or unit == 'archiv-wf' or not sample:
                continue
            target = {}
            source = item['title'] if unit == 'wf-sender' else item.get('issue_source', '')
            directory.attach(target, sample, query, source, unit=unit)
            for group in target['directory']:
                row = group['rows'][0]
                title = 'Namensspur · ' + group['name'] + ' · Archiv WF ' + str(row['year'])
                if row['dept']:
                    title += ' · ' + row['dept']
                if row['building']:
                    title += ' · Gebäude ' + row['building']
                links.append(dict(title=title, url=group['listing']))
        if links:
            item['research_links'] = list({link['url']: link for link in links}.values())[:5]
