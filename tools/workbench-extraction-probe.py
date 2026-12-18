"""Offline SauerkrautLM-GLiNEREL challenge. Synthetic German text only.

Default mode checks fixtures. --model-dir selects an existing local 314m
snapshot in an isolated glinerel-fast environment. No workbench imports,
archive paths, automatic model downloads or publication. Stdout only.
"""
import argparse
import json
import os
from pathlib import Path
import time

# Exact labelled spans. The deliberately uncertain department is scored
# separately, because a correctly located mention may still be a hypothesis.
CASES = [
    ('order', 'Besteller: Lindner (Abteilung: TR8).',
     [('requester', 'Lindner'), ('department', 'TR8')]),
    ('roles', 'Besteller: Berg / Kühn. Fotograf: Busch.',
     [('requester', 'Berg'), ('requester', 'Kühn'), ('photographer', 'Busch')]),
    ('assembly', 'Ansicht des Einschubs, Teil des Prüfstands MPG 7. Fabriknummer 0036.',
     [('equipment type code', 'MPG 7'), ('serial number', '0036')]),
    ('report', 'Senderöhre S462. Der Bericht behandelt die Triode SRS 467.',
     [('equipment type code', 'S462'), ('equipment type code', 'SRS 467')]),
    ('manufacturer', 'Der Messkopf wurde vom VEB Messwerk West hergestellt.',
     [('manufacturer', 'VEB Messwerk West')]),
    ('process', 'Der Bericht beschreibt das Beizen von Metallstiften.',
     [('manufacturing process', 'Beizen von Metallstiften')]),
    ('suffix', 'Röhren der Typen Z 573 S und Z 573 C.',
     [('equipment type code', 'Z 573 S'), ('equipment type code', 'Z 573 C')]),
    ('uncertain', 'Der Besteller dürfte in der Abteilung Messtechnik gearbeitet haben.',
     [('department', 'Messtechnik')]),
    ('negative', 'Beim Fußballspiel gewann die Mannschaft in der zweiten Halbzeit.', []),
    ('unknown', 'Besteller: k.A. Die Nummer des Regals ist unleserlich.', []),
]
LABELS = sorted({label for _,_,wanted in CASES for label,_ in wanted})
RELATIONS = ['works in', 'manufactured by', 'part of']


def bound(text, item):
    start,end = item.get('start'),item.get('end')
    return (type(start) is int and type(end) is int and 0 <= start < end <= len(text)
            and item.get('text')==text[start:end])


def evaluate(model):
    counts = dict(expected=0, matched=0, extra=0, unbound=0)
    for name,text,wanted in CASES:
        start = time.monotonic()
        result = model.extract(text, entities=LABELS, relations=RELATIONS)
        predicted = set()
        for item in result['entities']:
            if bound(text,item) and item['label'] in LABELS:
                predicted.add((item['label'],item['text']))
            else:
                counts['unbound'] += 1
        expected = set(wanted)
        for link in result['relations']:
            if not all(bound(text,link[k]) for k in ('head','tail')):
                counts['unbound'] += 1
        counts['matched'] += len(expected & predicted)
        counts['expected'] += len(expected)
        counts['extra'] += len(predicted-expected)
        print(json.dumps(dict(case=name,seconds=round(time.monotonic()-start,3),
                              missed=sorted(expected-predicted),extra=sorted(predicted-expected),
                              relations_for_review=result['relations']),ensure_ascii=False))
    print(json.dumps(counts))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-dir',type=Path)
    args = parser.parse_args()
    for name,text,wanted in CASES:
        if not all(text.count(phrase)==1 for _,phrase in wanted):
            raise ValueError(f'Check source boundaries for {name}')
    if args.model_dir is None:
        print(f'{len(CASES)} synthetic fixtures checked. No inference.')
        return
    folder = args.model_dir.resolve(strict=True)
    if not folder.is_dir() or not list(folder.glob('*.safetensors')):
        parser.error('Expected an existing local safetensors model directory')
    os.environ.update(HF_HUB_OFFLINE='1',HF_HUB_DISABLE_TELEMETRY='1')
    from glinerel_fast import GLiNERel
    evaluate(GLiNERel.from_pretrained(str(folder),device='cpu'))


if __name__ == '__main__':
    main()
