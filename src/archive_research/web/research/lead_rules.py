"""Shared, data-only source labels and search defaults for photo research."""
from pathlib import Path
import re
import tomllib

from archive_research.common import require
from archive_research.unit_config import UNITS
from archive_research.vocabulary import key


def load(data):
    rules, seen = [], set()
    require(set(data)-{'preparation'}=={'defaults','rule','image_search'} and set(data['defaults'])=={'inputs','unit','search'},
            'Invalid lead defaults')
    require(all(isinstance(methods,list) and set(methods)<={'DINOv3','CLIP','Abdruck'}
                for methods in data['image_search'].values()), 'Invalid image search')
    if 'preparation' in data:
        prep = data['preparation']
        goals = {'compare','use','people'}
        filters = {'exclude_code_prefixes','report_prefixes'}
        require(isinstance(prep,dict) and set(prep)==goals | filters,'Invalid preparation rules')
        categories = {'code','noun','person','process','department','other','long'}
        for goal in goals:
            order = prep[goal]
            require(isinstance(order,list) and len(order)==len(categories) and set(order)==categories,
                    'Invalid preparation order')
        for field in filters:
            require(isinstance(prep[field],list) and prep[field] and all(
                isinstance(v,str) and re.fullmatch('[A-ZÄÖÜ]{1,12}',v) for v in prep[field]),
                'Invalid code prefixes')
    for spec in data['rule']:
        rule = {**data['defaults'], **spec}
        require(set(rule) <= {'name','group','labels','roles','fields','inputs','unit','search','question'}
                and all(isinstance(rule.get(k),str) and rule[k].strip() for k in ('name','group'))
                and rule['search'] in ('Archiv','Katalog')
                and re.fullmatch(r'[\w-]*',rule['unit']), 'Invalid lead rule')
        for field in ('inputs','labels','roles','fields'):
            values = rule.get(field,[])
            require(isinstance(values,list) and all(isinstance(v,str) and 0<len(v.strip())<=60 for v in values),
                    'Invalid lead fields')
        require(rule['inputs'] and set(rule['inputs'])<={'title','description','caption','ocr'}
                and any(rule.get(k) for k in ('labels','roles','fields')), 'Invalid lead inputs')
        if 'question' in rule:
            require(isinstance(rule['question'],str) and '{value}' in rule['question'], 'Invalid lead question')
        for label in rule.get('labels',[]):
            require(key(label) not in seen,'Duplicate lead label')
            seen.add(key(label))
        rules.append(rule)
    require(rules,'Missing lead rules')
    return rules, data['image_search']


_DATA = tomllib.loads(Path(__file__).parents[1].joinpath('lead_rules.toml').read_text(encoding='utf-8'))
RULES, IMAGE_SEARCH = load(_DATA)
PREPARATION = _DATA['preparation']
require(all(not rule['unit'] or rule['unit'] in UNITS for rule in RULES), 'Unknown collection in lead rules')
LABELS = [label for rule in RULES for label in rule.get('labels',[])]
