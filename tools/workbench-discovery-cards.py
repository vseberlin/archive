#!/usr/bin/env python3
"""Render anonymous discovery audit cards as a self-contained offline HTML page."""

from html import escape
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

SCRIPT = """
'use strict';
const cards = Array.from(document.querySelectorAll('article[data-id]'));
const previous = document.getElementById('previous');
const next = document.getElementById('next');
const exportButton = document.getElementById('export');
const count = document.getElementById('count');
const complete = document.getElementById('complete');
let index = 0;

function answers() {
  return cards.flatMap(card => {
    const choice = card.querySelector('input:checked');
    return choice ? [{id: card.dataset.id, decision: choice.value}] : [];
  });
}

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
  const file = new Blob([JSON.stringify({answers: answers()}, null, 2) + '\\n'],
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


def _proposal(side, proposal):
    if proposal is None:
        content = '<p class="help">Kein Ergänzungsvorschlag vorhanden.</p>'
    else:
        text = escape(_string(proposal, "text"))
        evidence = _sources(proposal["evidence"])
        if not evidence:
            raise ValueError("a proposed change requires cited evidence")
        content = f'<p class="proposal-text">{text}</p>\n{evidence}'
    return f'<section class="proposal"><h3>{side}</h3>{content}</section>'


def _choices(index, left, right):
    options = (
        ("left", "Nur A speichern" if right else "A speichern", left),
        ("right", "Nur B speichern" if left else "B speichern", right),
        ("both", "Beide speichern", left and right),
        ("neither", "Keine Ergänzung speichern (vorhandene Vorschläge verwerfen)", True),
        ("unsure", "Unsicher", True),
    )
    parts = []
    for value, label, enabled in options:
        disabled = "" if enabled else " disabled"
        parts.append(f'<label><input type="radio" name="choice-{index}" '
                     f'value="{value}" autocomplete="off"{disabled}>{label}</label>')
    return "\n".join(parts)


def _card(index, card):
    identifier = escape(_string(card, "id"), quote=True)
    question = escape(_string(card, "question"))
    answer = escape(_string(card, "answer"))
    baseline = _sources(card["baseline"])
    if not baseline:
        baseline = '<p class="help">Keine Belege zur bisherigen Antwort vorhanden.</p>'
    sides = _proposal("A (links)", card["left"]) + _proposal("B (rechts)", card["right"])
    choices = _choices(index, card["left"] is not None, card["right"] is not None)
    hidden = " hidden" if index else ""
    return f'''<article data-id="{identifier}"{hidden}>
      <h2 tabindex="-1">{question}</h2>
      <section class="baseline">
        <h3>Bisherige Antwort</h3>
        <p class="answer">{answer}</p>
        <details><summary>Belege zur bisherigen Antwort anzeigen</summary>{baseline}</details>
      </section>
      <div class="sides">{sides}</div>
      <fieldset>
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
    if len(cards) > 12:
        raise ValueError("audit must contain at most 12 cards")
    identifiers = [_string(card, "id") for card in cards]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("audit card IDs must be unique")
    content = "\n".join(_card(index, card) for index, card in enumerate(cards))
    if not content:
        content = '<p>Keine Fragen für diese Stichprobe vorhanden.</p>'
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
<main>
  <h1>Prüfung zusätzlicher Archivbelege</h1>
  <p>Vergleichen Sie die Ergänzungen mit der bisherigen Antwort und prüfen Sie die hervorgehobenen Belegstellen.</p>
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
<script>{SCRIPT}</script>
</body>
</html>'''
