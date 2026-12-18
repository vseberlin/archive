"""Shared collection metadata. Readers still validate their own source contracts."""
from dataclasses import dataclass
from pathlib import Path
import re
import tomllib

from .contracts import require


@dataclass(frozen=True)
class Unit:
    slug: str
    label: str
    folder: str
    type: str
    catalogue: str = ''
    inventory_prefix: str = ''
    requires_context: bool = False
    aliases: tuple = ()
    formats: tuple = ()
    lookups: tuple = ()
    dino: tuple = ()


def load(data):
    require(isinstance(data,dict) and set(data)=={'units'}
            and isinstance(data['units'],dict) and data['units'], 'Missing unit definitions')
    units, folders, aliases = {}, set(), {}
    for slug, spec in data['units'].items():
        require(isinstance(spec,dict) and isinstance(slug,str) and re.fullmatch('[a-z0-9]+(?:-[a-z0-9]+)*', slug)
                and set(spec) <= set(Unit.__annotations__)-{'slug'}, 'Invalid unit configuration')
        name, folder = spec.get('label'), spec.get('folder',slug)
        require(isinstance(name,str) and name and name.isprintable() and name.strip()==name
                and isinstance(folder,str) and re.fullmatch(r'[\w][\w .-]*',folder)
                and folder.rstrip(' .')==folder and folder.casefold() not in folders, 'Unsafe or duplicate unit folder')
        folders.add(folder.casefold())
        values = dict(spec,folder=folder)
        for field in ('aliases','formats','lookups','dino'):
            seq = spec.get(field,[])
            require(isinstance(seq,list) and all(isinstance(s,str) and s and s.isprintable() and s.strip()==s for s in seq)
                    and len(seq)==len(set(seq)), 'Invalid unit options')
            values[field] = tuple(seq)
        require(spec.get('type') in ('newspaper','photographs','documents','objects'), 'Unknown collection type')
        u = Unit(slug, **values)
        require(isinstance(u.requires_context, bool) and u.catalogue in ('','photo','issue')
                and isinstance(u.inventory_prefix,str) and re.fullmatch('[A-Z0-9]*',u.inventory_prefix)
                and set(u.lookups)<= {'research','photo','figure'}
                and set(u.dino)<= {'pilot','batch'}
                and set(u.formats)<= {'photo_ocr','pdf_passage','ocr_passage','caption','native_text','ocr'},
                'Unsupported reader or format')
        require(not u.lookups or u.lookups in (('photo',),('photo','figure'),('research',)),
                'Unsupported lookup combination')
        require(('photo_ocr' not in u.formats or u.catalogue=='photo')
                and (not {'pdf_passage','ocr_passage'}.intersection(u.formats) or u.catalogue=='issue')
                and (u.catalogue!='issue' or u.type=='newspaper')
                and (u.catalogue!='photo' or u.type=='photographs'), 'Incompatible reading profile')
        for label in (slug,name,*u.aliases):
            require(aliases.setdefault(label.casefold(),slug)==slug, 'Ambiguous collection name')
        units[slug] = u
    return units


UNITS = load(tomllib.loads(Path(__file__).with_name('units.toml').read_text(encoding='utf-8')))
UNIT_FOLDERS = {k:u.folder for k,u in UNITS.items()}
CORE = {k:u.folder for k,u in UNITS.items() if u.catalogue}

# These legacy adapters have fixed identity, verification and file contracts.
# Reassigning their slugs would reinterpret existing evidence.
require({k:(UNITS[k].catalogue,folder) for k,folder in CORE.items()} ==
        {'tfa':('photo','tfa'),'wf-sender':('issue','wf-sender')}, 'Incompatible catalogue binding')
require(UNITS['tfa'].inventory_prefix=='TFA', 'Changed inventory namespace')


def catalogue(unit):
    return UNITS[unit].catalogue if unit in UNITS else ''


def record_type(key):
    parts = key.split(':', 2)
    return (catalogue(parts[0]), parts[1]) if len(parts)==3 else ('', '')


def label(unit):
    return UNITS[unit].label if unit in UNITS else unit


def publications():
    return {name:u.slug for u in UNITS.values() if u.type=='newspaper' for name in (u.label,*u.aliases)}
