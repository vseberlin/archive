#!/usr/bin/env python3
"""Render anonymous discovery audit cards as a self-contained offline HTML page."""

from collections import Counter
from copy import deepcopy
from hashlib import sha256
from html import escape
import json
from urllib.parse import urlsplit


STYLE = """
:root { color-scheme: light; font-family: system-ui, sans-serif; color: #242927;
        background: #f3f4f1; line-height: 1.55; }
* { box-sizing: border-box; }
body { margin: 0; }
main { max-width: 80rem; margin: auto; padding: 1.5rem; }
h1, h2, h3 { line-height: 1.25; }
h1 { margin-top: 0; font-size: 1.6rem; }
h2 { font-size: 1.4rem; overflow-wrap: anywhere; }
h3 { font-size: 1.05rem; margin-top: 0; }
p { margin: .6rem 0; overflow-wrap: anywhere; }
nav, .review-actions { display: flex; flex-wrap: wrap; align-items: center;
                       gap: .75rem; margin: 1rem 0; }
button { font: inherit; border: 1px solid #536359; border-radius: .4rem;
         background: white; color: #263d31; padding: .55rem .85rem; cursor: pointer; }
button:disabled { opacity: .48; cursor: default; }
#export { background: #263d31; color: white; }
:focus-visible { outline: 3px solid #325b9d; outline-offset: 3px; }
[hidden] { display: none !important; }
article { background: white; padding: 1.4rem; border: 1px solid #d5dad4;
          border-radius: .65rem; }
.baseline { background: #f5f6f3; padding: 1rem; border-radius: .4rem; }
.sides { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));
         gap: 1rem; margin: 1rem 0; }
.proposal { border: 1px solid #d5dad4; border-radius: .4rem; padding: 1rem; }
.proposal-text, .answer, blockquote { white-space: pre-wrap; overflow-wrap: anywhere; }
.source { border-top: 1px solid #dde1dc; margin-top: .9rem; padding-top: .75rem; }
a { color: #225896; text-underline-offset: .15em; overflow-wrap: anywhere; }
.source-meta { font-size: .82rem; color: #4a544e; overflow-wrap: anywhere; }
blockquote { padding-left: .75rem; margin: .5rem 0; border-left: 2px solid #bcc6bb; }
mark { color: #252009; background: #ffea85; }
summary { cursor: pointer; color: #31523e; }
fieldset { border: 1px solid #aeb9af; border-radius: .4rem; padding: .8rem 1rem; }
legend { font-weight: 600; }
fieldset label { display: flex; align-items: baseline; gap: .5rem; padding: .4rem 0; }
fieldset label:has(input:disabled) { color: #727a75; }
input { accent-color: #31523e; }
.help { color: #4a544e; }
@media (max-width: 48rem) {
  main { padding: .75rem; }
  article { padding: .85rem; }
  .sides { grid-template-columns: 1fr; }
}
"""

SCRIPT_START = """
'use strict';
const cards = Array.from(document.querySelectorAll('article[data-id]'));
const previous = document.getElementById('previous');
const next = document.getElementById('next');
const exportButton = document.getElementById('export');
const count = document.getElementById('count');
const complete = document.getElementById('complete');
let index = 0;

"""

LEGACY_ANSWERS = """
function answers() {
  return cards.flatMap(card => {
    const choice = card.querySelector('input:checked');
    return choice ? [{id: card.dataset.id, decision: choice.value}] : [];
  });
}
"""

BOUND_ANSWERS = """
function answers() {
  return cards.flatMap(card => {
    const choice = card.querySelector('.save-choice input:checked');
    const facts = {};
    for (const fact of card.querySelectorAll('input[data-side]:checked')) {
      facts[fact.dataset.side] = fact.value;
    }
    if (!choice && Object.keys(facts).length === 0) return [];
    const answer = {id: card.dataset.id};
    if (choice) answer.decision = choice.value;
    if (Object.keys(facts).length) answer.facts = facts;
    return [answer];
  });
}
"""

SCRIPT_CONTROLS = """
function updateCount() {
  const reviewed = answers().length;
  complete.textContent = `${reviewed} von ${cards.length} bewertet`;
  exportButton.disabled = reviewed === 0;
}

function showCard(moveFocus) {
  cards.forEach((card, i) => { card.hidden = i !== index; });
  previous.disabled = index === 0;
  next.disabled = index + 1 >= cards.length;
  count.textContent = cards.length ? `Frage ${index + 1} von ${cards.length}` : '';
  if (moveFocus && cards.length) cards[index].querySelector('h2').focus();
}

previous.addEventListener('click', () => {
  if (index > 0) { index--; showCard(true); }
});
next.addEventListener('click', () => {
  if (index + 1 < cards.length) { index++; showCard(true); }
});
for (const card of cards) {
  const choices = card.querySelectorAll('input[type="radio"]');
  for (const choice of choices) {
    choice.checked = false;
    choice.addEventListener('change', updateCount);
  }
  card.querySelector('.clear').addEventListener('click', () => {
    for (const choice of choices) choice.checked = false;
    updateCount();
    card.querySelector('legend').focus();
  });
}
exportButton.addEventListener('click', () => {
"""
LEGACY_EXPORT = """  const file = new Blob([JSON.stringify({answers: answers()}, null, 2) + '\\n'],
"""
BOUND_EXPORT = """  const file = new Blob([JSON.stringify({version: 2,
                        binding: document.querySelector('main').dataset.binding,
                        answers: answers()}, null, 2) + '\\n'],
"""
SCRIPT_END = """
                        {type: 'application/json'});
  const url = URL.createObjectURL(file);
  const a = document.createElement('a');
  a.href = url;
  a.download = 'archiv-entdeckungen-bewertungen.json';
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
showCard(false);
updateCount();
"""
SCRIPT = SCRIPT_START.rstrip('\n') + '\n' + LEGACY_ANSWERS + SCRIPT_CONTROLS + LEGACY_EXPORT + SCRIPT_END.lstrip('\n')
BOUND_SCRIPT = SCRIPT_START.rstrip('\n') + '\n' + BOUND_ANSWERS + SCRIPT_CONTROLS + BOUND_EXPORT + SCRIPT_END.lstrip('\n')

FACTS = {
    "N": "Neue, belegte Tatsache",
    "K": "Unabhängige Bestätigung",
    "C": "Ergänzender Kontext",
    "D": "Bereits enthalten / Wiederholung",
    "U": "Ohne Bezug zur Frage",
    "?": "Unsicher",
}
SIDES = ("left", "right")
ARMS = ("ordinary", "discovery")


def _string(record, field):
    value = record[field]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a nonempty string")
    return value


def _source(source):
    title = escape(_string(source, "title"))
    key = escape(_string(source, "key"))
    revision = escape(_string(source, "revision"))
    url = _string(source, "url")
    parsed = urlsplit(url)
    if (parsed.scheme != "http" or parsed.netloc != "127.0.0.1:8785"
            or not parsed.path.startswith("/") or "\\" in url
            or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url)):
        raise ValueError("source URL must be an absolute loopback workbench URL")
    excerpt = _string(source, "text")
    quote = _string(source, "quote")
    before, found, after = excerpt.partition(quote)
    if not found:
        raise ValueError("source quote does not occur verbatim in its excerpt")
    highlighted = escape(before) + "<mark>" + escape(found) + "</mark>" + escape(after)
    return f'''<div class="source">
      <a href="{escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">{title}</a>
      <div class="source-meta">Quellenschlüssel {key}<br>Revision {revision}</div>
      <blockquote>{highlighted}</blockquote>
    </div>'''


def _sources(sources):
    return "\n".join(_source(source) for source in sources)


def _proposal(side, proposal, facts=""):
    if proposal is None:
        content = '<p class="help">Kein Ergänzungsvorschlag vorhanden.</p>'
    else:
        text = escape(_string(proposal, "text"))
        evidence = _sources(proposal["evidence"])
        if not evidence:
            raise ValueError("a proposed change requires cited evidence")
        content = f'<p class="proposal-text">{text}</p>\n{evidence}'
    return f'<section class="proposal"><h3>{side}</h3>{content}{facts}</section>'


def _fact_choices(index, side, proposal):
    if proposal is None:
        return ""
    parts = []
    for value, label in FACTS.items():
        parts.append(f'<label><input type="radio" name="fact-{index}-{side}" '
                     f'data-side="{side}" value="{value}" autocomplete="off">{label}</label>')
    return ('<fieldset><legend tabindex="-1">Fachliche Beurteilung (optional)</legend>\n'
            + '\n'.join(parts) + '</fieldset>')


def _choices(index, left, right, bound=False):
    options = (
        ("left", "Nur A speichern" if right else "A speichern", left),
        ("right", "Nur B speichern" if left else "B speichern", right),
        ("both", "Beide speichern", left and right),
        ("neither", "Keine Ergänzung speichern (vorhandene Vorschläge verwerfen)", True),
        ("unsure", "Unsicher", True),
    )
    if bound:
        options += (("skip", "Speicherentscheidung überspringen", True),)
    parts = []
    for value, label, enabled in options:
        disabled = "" if enabled else " disabled"
        parts.append(f'<label><input type="radio" name="choice-{index}" '
                     f'value="{value}" autocomplete="off"{disabled}>{label}</label>')
    return "\n".join(parts)


def _card(index, card, bound=False):
    identifier = escape(_string(card, "id"), quote=True)
    question = escape(_string(card, "question"))
    answer = escape(_string(card, "answer"))
    baseline = _sources(card["baseline"])
    if not baseline:
        baseline = '<p class="help">Keine Belege zur bisherigen Antwort vorhanden.</p>'
    left = _fact_choices(index, "left", card["left"]) if bound else ""
    right = _fact_choices(index, "right", card["right"]) if bound else ""
    sides = _proposal("A (links)", card["left"], left) + _proposal("B (rechts)", card["right"], right)
    choices = _choices(index, card["left"] is not None, card["right"] is not None, bound)
    choice_class = ' class="save-choice"' if bound else ""
    hidden = " hidden" if index else ""
    return f'''<article data-id="{identifier}"{hidden}>
      <h2 tabindex="-1">{question}</h2>
      <section class="baseline">
        <h3>Bisherige Antwort</h3>
        <p class="answer">{answer}</p>
        <details><summary>Belege zur bisherigen Antwort anzeigen</summary>{baseline}</details>
      </section>
      <div class="sides">{sides}</div>
      <fieldset{choice_class}>
        <legend tabindex="-1">Welche Ergänzungen würden Sie speichern?</legend>
        {choices}
      </fieldset>
      <div class="review-actions">
        <button type="button" class="clear">Bewertung zurücksetzen</button>
      </div>
    </article>'''


def render(cards):
    """Return HTML for at most twelve cards already anonymized by the caller.

    Export contains only explicit decisions as {answers: [{id, decision}]}.
    Method assignments and provisional machine judgments stay with the caller.
    """
    return _render_page(cards)


def _render_page(cards, binding=None):
    if len(cards) > 12:
        raise ValueError("audit must contain at most 12 cards")
    identifiers = [_string(card, "id") for card in cards]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("audit card IDs must be unique")
    content = "\n".join(_card(index, card, binding is not None) for index, card in enumerate(cards))
    if not content:
        content = '<p>Keine Fragen für diese Stichprobe vorhanden.</p>'
    binding_attribute = f' data-binding="{binding}"' if binding is not None else ""
    script = SCRIPT if binding is None else BOUND_SCRIPT
    guidance = ""
    if binding is not None:
        guidance = ('\n  <p>Entscheiden Sie unabhängig voneinander, welche Vorschläge Sie speichern würden '
                    'und wie Sie deren fachlichen Gehalt beurteilen. Beide Angaben sind freiwillig.</p>')
    return f'''<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Content-Security-Policy"
        content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
  <meta name="referrer" content="no-referrer">
  <title>Prüfung zusätzlicher Archivbelege</title>
  <style>{STYLE}</style>
</head>
<body>
<main{binding_attribute}>
  <h1>Prüfung zusätzlicher Archivbelege</h1>
  <p>Vergleichen Sie die Ergänzungen mit der bisherigen Antwort und prüfen Sie die hervorgehobenen Belegstellen.</p>{guidance}
  <p class="help">Ihre Bewertungen bleiben nur während dieser Sitzung im Arbeitsspeicher. Exportieren Sie vor dem Schließen oder Neuladen die JSON-Datei. Der Export enthält ausschließlich ausdrücklich bewertete Fragen. Quellenlinks öffnen den lokalen Workbench in einem neuen Tab.</p>
  <nav aria-label="Fragen und Export">
    <button type="button" id="previous">Vorherige Frage</button>
    <span id="count" aria-live="polite"></span>
    <button type="button" id="next">Nächste Frage</button>
    <span id="complete" aria-live="polite"></span>
    <button type="button" id="export" disabled>Bewertungen als JSON exportieren</button>
  </nav>
  <noscript>Für Navigation und Export muss JavaScript lokal im Browser aktiviert sein.</noscript>
  {content}
</main>
<script>{script}</script>
</body>
</html>'''


def _digest(value):
    data = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return sha256(data.encode('utf-8')).hexdigest()


def _card_token(run, seed, entry):
    return _digest({"version": 2, "run": run, "seed": seed, "card": entry})


def _validate_assignment(entry):
    card = entry["content"]
    _string(card, "id")
    _string(entry, "topic")
    _string(entry, "group")
    if {entry[side]["arm"] for side in SIDES} != set(ARMS):
        raise ValueError("a card must contain one assignment per method")
    for side in SIDES:
        assignment = entry[side]
        if assignment["label"] not in FACTS:
            raise ValueError("invalid machine factual label")
        if type(assignment["new"]) is not bool:
            raise ValueError("invalid machine novelty flag")
        if card[side] is None:
            if assignment["alias"] is not None or assignment["proposal_id"] is not None:
                raise ValueError("empty side has a proposal assignment")
        else:
            _string(assignment, "alias")
            _string(assignment, "proposal_id")


def render_bound(cards, mapping, run):
    """Return the anonymous HTML and a private key bound to its run and content.

    The caller supplies a run identity, with one mapping per original card ID.
    Keep the key privately: it contains the exact shown proposal/evidence and the
    method assignments. Only opaque card and packet digests are exposed in HTML.
    """
    if not isinstance(run, (str, dict)) or not run:
        raise ValueError("a run identity is required")
    seed = _string(mapping, "seed")
    original_ids = [_string(card, "id") for card in cards]
    if len(set(original_ids)) != len(cards) or set(original_ids) != set(mapping["cards"]):
        raise ValueError("card IDs and mapping must match uniquely")
    packet = {"version": 2, "run": deepcopy(run), "seed": seed, "cards": {}}
    shown = []
    for card in cards:
        entry = deepcopy(mapping["cards"][card["id"]])
        entry["content"] = deepcopy(card)
        _validate_assignment(entry)
        token = _card_token(run, seed, entry)
        packet["cards"][token] = entry
        shown.append(dict(card, id=token))
    binding = _digest(packet)
    return _render_page(shown, binding), dict(packet, binding=binding)


def score_bound(key, export):
    """Validate the private key and the associated explicit offline decisions.

    Packet digests detect accidental mixing or editing; they are public hashes,
    not signatures. A missing factual judgment, or uncertainty on either side,
    contributes no factual comparison. Saving and factual labels are independent.
    """
    if (not isinstance(key, dict) or not isinstance(export, dict)
            or key.get("version") != 2 or export.get("version") != 2):
        raise ValueError("a version 2 bound key and export are required")
    if set(key) != {"version", "run", "seed", "cards", "binding"}:
        raise ValueError("invalid bound key")
    packet = {field: value for field, value in key.items() if field != "binding"}
    if key["binding"] != _digest(packet) or export.get("binding") != key["binding"]:
        raise ValueError("review binding does not match key and export")
    cards = key["cards"]
    for token, entry in cards.items():
        if token != _card_token(key["run"], key["seed"], entry):
            raise ValueError("review card token does not match its assignment and content")
        _validate_assignment(entry)

    if set(export) != {"version", "binding", "answers"} or not isinstance(export["answers"], list):
        raise ValueError("invalid bound review export")
    used = set()
    counts = Counter({arm + suffix: 0 for arm in ARMS for suffix in ("_saved", "_rejected")})
    counts.update({"agreements": 0, "disagreements": 0, "unsure": 0, "skipped": 0})
    factual = {arm: {"agreements": 0, "disagreements": 0} for arm in ARMS}
    for answer in export["answers"]:
        if not isinstance(answer, dict) or set(answer) - {"id", "decision", "facts"}:
            raise ValueError("invalid review answer")
        token = answer.get("id")
        if not isinstance(token, str) or token not in cards or token in used:
            raise ValueError("unknown or repeated review card token")
        used.add(token)
        entry = cards[token]
        vote = answer.get("decision")
        if "decision" in answer and vote not in (*SIDES, "both", "neither", "unsure", "skip"):
            raise ValueError("invalid save decision")
        facts = answer.get("facts", {})
        if not isinstance(facts, dict) or set(facts) - set(SIDES) or (vote is None and not facts):
            raise ValueError("invalid or empty factual review")
        if vote == "unsure":
            counts["unsure"] += 1
        elif vote == "skip":
            counts["skipped"] += 1
        for side in SIDES:
            assignment = entry[side]
            save = vote in ("both", side)
            if entry["content"][side] is None:
                if save or side in facts:
                    raise ValueError("cannot review a proposal on an empty side")
                continue
            arm = assignment["arm"]
            if vote in (*SIDES, "both", "neither"):
                counts[arm + ("_saved" if save else "_rejected")] += 1
            if side in facts:
                label = facts[side]
                expected = assignment["label"]
                if not isinstance(label, str) or label not in FACTS:
                    raise ValueError("invalid human factual label")
                if "?" not in (label, expected):
                    result = "agreements" if label == expected else "disagreements"
                    counts[result] += 1
                    factual[arm][result] += 1
    return {"counts": dict(counts), "factual": factual, "unreviewed": len(cards) - len(used)}
