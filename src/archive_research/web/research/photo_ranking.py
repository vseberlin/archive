"""Small, explainable comparison of catalogue subjects and cited passages."""
import re
from dataclasses import dataclass
from datetime import date

from archive_research.vocabulary import key
from . import description_leads, lead_rules


@dataclass(frozen=True)
class Subject:
    words: frozenset
    day: str
    requesters: frozenset
    departments: frozenset


def subject(metadata):
    text = (metadata.get('description') or '')[:12000]
    # Do not let a copied requester biography stand in for the depicted subject.
    label = next((match for match in description_leads.LABEL.finditer(text)
                  if not match[1].lower().startswith(('fabr','seriennummer'))),None)
    opening = text[:label.start()] if label else text
    opening = opening.partition('Die Fotobestellung kam aus')[0]
    words = frozenset(re.findall(r'[a-zäöüß]{5,}', (opening or metadata.get('title') or '').lower()))
    words = words.difference(description_leads.GENERIC, {'einer','eines','einem','einen','sowie','durch',
                             'hinten','vorne','gesamtansicht','teilansicht','bestellung','siehe'})
    day = ''
    printed = metadata.get('date_text') or ''
    match = re.fullmatch(r'(\d{1,2})\.(\d{1,2})\.(\d{4})', printed.strip())
    if match:
        try:
            day = date(*map(int, reversed(match.groups()))).strftime('%d.%m.%Y')
        except ValueError:
            pass
    fields = list(description_leads._fields(text))
    def values(role):
        rule = next((r for r in lead_rules.RULES if r['name']==role), {})
        labels = {key(v) for v in rule.get('labels', [])}
        found = [v for k,v in fields if key(k) in labels]
        found.extend(metadata.get(k) for k in rule.get('fields', []))
        return frozenset(key(v) for v in found if isinstance(v,str) and v.strip())
    return Subject(words, day, values('Besteller'), values('Abteilung'))


def compare(seed, other):
    common = seed.words & other.words
    similarity = len(common) / max(1, len(seed.words | other.words))
    same_day = bool(seed.day and seed.day == other.day)
    names = seed.requesters & other.requesters
    departments = seed.departments & other.departments
    reasons = []
    if common:
        reasons.append('Motiv · ' + ', '.join(sorted(common, key=lambda w: (-len(w),w))[:2]))
    if same_day:
        reasons.append(other.day)
    if names:
        reasons.append('gleicher Besteller')
    if departments:
        reasons.append('gleiche Abteilung')
    # A missing date contributes nothing. Prefer the actual component over
    # incidental shared metadata, especially in large same-day orders.
    return (similarity + .25 * same_day + .15 * bool(names), bool(departments)), reasons


def context(seed, text, query=''):
    words = set(re.findall(r'[a-zäöüß]{5,}', text.lower()))
    common = seed.words & words
    if query:
        common = {w for w in common if not w.startswith(key(query))}
    return sorted(common, key=lambda w: (-len(w), w))


def annotate_study(items, sources, terms):
    """Explain connections without changing the order of the archive results."""
    seeds = [(i,subject(dict(description=i['text'], title=i.get('caption'), date_text=i.get('date_text'))))
             for i in sources if i.get('kind')=='Foto' and i.get('text')]
    if not seeds and not terms:
        return items
    def annotate(i):
        if i.get('staff_only') or (i.get('crop') and not i.get('reviewed')):
            return
        nearby = i['reviewed'] if i.get('crop') else i.get('snippet') or i.get('text') or ''
        if i.get('kind') == 'Foto':
            other = subject(dict(description=i['text'], title=i.get('caption'), date_text=i.get('date_text')))
            _, reasons, source = max(((*compare(s,other), source) for source,s in seeds
                                        if source['id'] != i['id']), key=lambda x:x[0],
                                        default=((0,False),[],None))
            if reasons:
                reasons.insert(0,'Vergleich mit '+source['title'])
        else:
            common = context(seeds[0][1], nearby, i.get('query','')) if seeds else []
            reasons = ['Kontext · ' + ', '.join(common[:2])] if common else []
        extra = [t for t in terms if re.search(r'(?<!\w)' + re.escape(t) + r'(?!\w)',nearby,re.I)]
        if extra:
            reasons.append('Weitere Spur · ' + extra[0])
        if reasons:
            i['reason'] += ' · ' + ' · '.join(reasons)
    for item in items:
        annotate(item)
    return items
