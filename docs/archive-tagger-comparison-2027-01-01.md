# Does a German tagger earn its place in the archive pipeline?

1 January 2027 · [vseberlin/archive at f3a0a6b](https://github.com/vseberlin/archive/tree/f3a0a6bc1ad766cc74ae5b0967e75aeafeed3369) · Component comparison

**Keep the dependency list unchanged for now.** Share the date handling already present in the caption reader and keep the existing identifier and conflicting-year checks. If unfamiliar names are a bottleneck on real OCR, try a single optional mention detector during ingestion. Require source evidence for every accepted relationship.

This small diagnostic uses published test examples and constructed German text. It measures passage acceptance, mention extraction and one relation separately. No archive originals, private question logs, live database, graph traversal, ranking or end-to-end search were used. All personal affiliations below are fictional test sentences. No software or plan changes were made to the repository.

## 1. Dated buildings and cost centres

Each question requires the exact identifier and a supported year in the same passage. The 88 examples contain 23 positives and 65 negatives. The two labels “hit” and “pass” both indicate correct decisions. A false hit accepts an unsupported date. A miss drops a supported one.

| Method | Hits / 23 | Misses | False hits / 65 | Correct rejections | Diagnostic / 24 | Existing / 48 | Follow-up / 16 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Current local | 9 | 14 | 2 | 63 | 16 | 48 | 8 |
| Local + existing caption date pattern | 13 | 10 | 2 | 63 | 18 | 48 | 10 |
| Local + GLiNEREL date spans | 13 | 10 | 2 | 63 | 18 | 48 | 10 |
| Local + GELECTRA | 19 | 4 | 4 | 61 | 21 | 46 | 13 |
| Local + dateparser | 18 | 5 | 11 | 54 | 19 | 42 | 11 |

The first 24 examples include the [published quantity failures](https://github.com/vseberlin/archive/blob/f3a0a6bc/docs/archive-numeric-search-review-2026-12-31.md) and [date-boundary failures](https://github.com/vseberlin/archive/blob/f3a0a6bc/docs/archive-numeric-search-audit-2026-12-31.md). The next 48 reproduce the inputs from [test_numeric_directory_retry_keeps_identifier_and_year](https://github.com/vseberlin/archive/blob/f3a0a6bc/tests/test_graph_comparison.py#L53-L75) at the passage check. The last 16 are additional stress cases written after the first experiment, including mixed years and subjects. Several examples use closely related templates. Treat these numbers as diagnostics. They cannot estimate production accuracy.

**How the comparison works.** The baseline runs the repository’s [question_terms and scopes](https://github.com/vseberlin/archive/blob/f3a0a6bc/src/archive_research/web/research/question_search.py#L212-L252) in isolation without issue metadata. Each alternative independently proposes date spans before matching. The scratch adapter protects periods within those spans from sentence splitting. It retains the local exact identifier, scope, range, other-code and conflicting four-digit number checks. If the original year check fails, the adapter also accepts a date span in the cleaned passage containing the requested printed year, subject to those safeguards. Because this is a fallback, an incorrect local acceptance can survive. The trial uses surface matching on short examples. A real index needs exact source offsets and relations.

- The no-dependency variant reuses the date value inside [description_leads.DATE](https://github.com/vseberlin/archive/blob/f3a0a6bc/src/archive_research/web/research/description_leads.py#L38-L40) without the caption prefix. Only matches longer than a bare year count as additional dates. This is a proposed change.
- GELECTRA provides DATE spans. The two new false positives in the 48 existing examples are “KSt. 682 fertigte 1961 Geräte” and “Gebäude 12 fertigte 1961 Geräte”. Its raw output also labelled “Jahr 1961” in “pro Jahr 1961 Geräte” as a date.
- GLiNEREL used the focused labels “date” and “quantity” with default thresholds. The broader label set used for relationship extraction missed dates more often. The focused run and local reuse agreed on every guarded decision.
- dateparser used search_dates in German, DMY order, a fixed base of 1 January 2027 and a required year. Only matching printed years counted. These results concern discovery in running text. Normalizing a known date is a separate task.

**What happens if the conflicting-number check is relaxed?** In this exploratory version, the fallback only rejects competing dates that its extractor marks within the scope. It retains range and identifier checks.

| Relaxed fallback | Hits / 23 | False hits / 65 |
| --- | --- | --- |
| Caption dates | 17 | 4 |
| GELECTRA | 23 | 4 |
| GLiNEREL | 14 | 2 |
| dateparser | 18 | 12 |

The relaxed caption method recovered the 1500-device example. It also accepted a March 1964 date for building 14 when the question asked about building 12. An explicit link between the date and the right event matters.

## 2. People and organizations

Twelve affirmative sentences each contain one person and one organization. Six first names are in the local list and six are outside it. Six organizations are in the local recognizer. An exact match requires the correct type and full printed name. Additional or partial spans count separately. The [local projection](https://github.com/vseberlin/archive/blob/f3a0a6bc/src/archive_research/web/ingest/graph_population.py#L90-L107) gets credit for detecting AEG even though it deliberately flags the abbreviation. Recognition gives no permission to traverse a graph link.

| Method | People / 12 | Extra PER | People with local / 12 | Organizations / 12 | Extra ORG | Organizations with local / 12 |
| --- | --- | --- | --- | --- | --- | --- |
| Local | 6 | 0 | 6 | 6 | 0 | 6 |
| spaCy small | 12 | 1 | 12 | 6 | 0 | 11 |
| SBB | 12 | 1 | 12 | 5 | 1 | 10 |
| GLiNEREL | 12 | 0 | 12 | 11 | 1 | 12 |

The combined columns take a simple union of the local and model mentions. That increases coverage and retains mistakes. For example, both spaCy and SBB interpreted part or all of “Carl Zeiss Jena” as a person. None of the three named-entity trials used noisy archive OCR, initials or an independent sample of negative texts.

| Test sentence | Local PER / ORG | spaCy | SBB | GLiNEREL |
| --- | --- | --- | --- | --- |
| Hans Müller arbeitete bei AEG. | Hans Müller / AEG | Hans Müller / AEG | Hans Müller / AEG | Hans Müller / AEG |
| Ingrid Schulz arbeitete im Kabelwerk Oberspree. | Ingrid Schulz / Kabelwerk Oberspree | Ingrid Schulz / – | Ingrid Schulz / – | Ingrid Schulz / Kabelwerk Oberspree |
| Peter Schmidt arbeitete im Werk für Fernsehelektronik. | Peter Schmidt / Werk für Fernsehelektronik | Peter Schmidt / – | Peter Schmidt / – | Peter Schmidt / Fernsehelektronik |
| Helga Weber arbeitete im Kombinat Robotron. | Helga Weber / Kombinat Robotron | Helga Weber / – | Helga Weber / – | Helga Weber / Kombinat Robotron |
| Kurt Lehmann arbeitete bei Siemens. | Kurt Lehmann / – | Kurt Lehmann / Siemens | Kurt Lehmann / Siemens | Kurt Lehmann / Siemens |
| Ursula Fischer arbeitete an der Universität Leipzig. | Ursula Fischer / – | Ursula Fischer / Universität Leipzig | Ursula Fischer / Universität Leipzig | Ursula Fischer / Universität Leipzig |
| Detlef Krüger arbeitete im Berliner Glühlampenwerk. | – / Berliner Glühlampenwerk | Detlef Krüger / – | Detlef Krüger / – | Detlef Krüger / Berliner Glühlampenwerk |
| Waltraud Hoffmann arbeitete im Transformatorenwerk Oberschöneweide. | – / Transformatorenwerk Oberschöneweide | Waltraud Hoffmann / – | Waltraud Hoffmann / – | Waltraud Hoffmann / Transformatorenwerk Oberschöneweide |
| Margarete Berger arbeitete bei Carl Zeiss Jena. | – / – | Margarete Berger, Carl Zeiss Jena / – | Margarete Berger, Carl Zeiss / – | Margarete Berger / Carl Zeiss Jena |
| Sven Richter arbeitete bei der Deutschen Reichsbahn. | – / – | Sven Richter / Deutschen Reichsbahn | Sven Richter / Deutschen Reichsbahn | Sven Richter / Deutschen Reichsbahn |
| Erika Baumann arbeitete beim VEB Funkwerk Köpenick. | – / – | Erika Baumann / VEB Funkwerk Köpenick | Erika Baumann / VEB Funkwerk | Erika Baumann / VEB Funkwerk Köpenick |
| Ralf Wagner arbeitete bei der Deutschen Post. | – / – | Ralf Wagner / Deutschen Post | Ralf Wagner / Deutschen Post | Ralf Wagner / Deutschen Post |

## 3. Employment and negation

Each positive sentence above was paired with a version containing “nie” after “arbeitete”. A correct response to each negative would withhold the positive employment link. The local projection only proposes mentions here. There is no equivalent employment predicate to score. Model scores are raw extraction scores.

The broad GLiNEREL prompt used person, organization, department, cost center, equipment, date, quantity and building with works for, tested, produced and located in. The focused English prompt used person, organization and works for. The German one used Person, Organisation and arbeitet für. Default cutoffs were 0.5 for entities and 0.25 for relations. The 0.95 results are a sensitivity check on the same examples.

| Prompt | Cutoff | Positive links / 12 | Exact positive endpoints / 12 | False links on negatives / 12 | False links with both exact endpoints |
| --- | --- | --- | --- | --- | --- |
| Broad | 0.25 | 12 | 11 | 12 | 11 |
| Broad | 0.95 | 9 | 9 | 7 | 7 |
| Focused English | 0.25 | 12 | 11 | 12 | 11 |
| Focused English | 0.95 | 5 | 5 | 2 | 2 |
| Focused German | 0.25 | 12 | 11 | 12 | 11 |
| Focused German | 0.95 | 5 | 5 | 1 | 1 |


| Negated test sentence | Broad prompt, affirmative counterpart | Broad prompt, negated input |
| --- | --- | --- |
| Hans Müller arbeitete nie bei AEG. | AEG (0.9959) | AEG (0.9885) |
| Ingrid Schulz arbeitete nie im Kabelwerk Oberspree. | Kabelwerk Oberspree (0.9593) | Kabelwerk Oberspree (0.8822) |
| Peter Schmidt arbeitete nie im Werk für Fernsehelektronik. | Fernsehelektronik (0.9063) | Fernsehelektronik (0.9027) |
| Helga Weber arbeitete nie im Kombinat Robotron. | Kombinat Robotron (0.9575) | Kombinat Robotron (0.8668) |
| Kurt Lehmann arbeitete nie bei Siemens. | Siemens (0.9936) | Siemens (0.9872) |
| Ursula Fischer arbeitete nie an der Universität Leipzig. | Universität Leipzig (0.9839) | Universität Leipzig (0.9522) |
| Detlef Krüger arbeitete nie im Berliner Glühlampenwerk. | Berliner Glühlampenwerk (0.8754) | Berliner Glühlampenwerk (0.7039) |
| Waltraud Hoffmann arbeitete nie im Transformatorenwerk Oberschöneweide. | Transformatorenwerk Oberschöneweide (0.9262) | Transformatorenwerk Oberschöneweide (0.8373) |
| Margarete Berger arbeitete nie bei Carl Zeiss Jena. | Carl Zeiss Jena (0.9900) | Carl Zeiss Jena (0.9686) |
| Sven Richter arbeitete nie bei der Deutschen Reichsbahn. | Deutschen Reichsbahn (0.9927) | Deutschen Reichsbahn (0.9817) |
| Erika Baumann arbeitete nie beim VEB Funkwerk Köpenick. | VEB Funkwerk Köpenick (0.9734) | VEB Funkwerk Köpenick (0.9521) |
| Ralf Wagner arbeitete nie bei der Deutschen Post. | Deutschen Post (0.9954) | Deutschen Post (0.9850) |

## 4. Dependencies and CPU cost

Measured in disposable Python 3.12 environments, batch size one, warm calls on one CPU thread. The times are approximate per short input and exclude startup, database work and loading weights. The local scopes and projection calls are separate operations. Model workloads also differ. These figures describe this test machine only. Model storage excludes Python libraries.

The [project configuration](https://github.com/vseberlin/archive/blob/f3a0a6bc/pyproject.toml#L6-L22) declares an empty core dependency list. Its optional embedding stack pins a different CPU PyTorch version. This benchmark used PyTorch 2.10.0+cpu in isolation. Compatibility with the project’s pinned environment remains untested.

| Component | Observed ms / input | Approx. model folder | Runtime used |
| --- | --- | --- | --- |
| Local scopes | 0.0111 | – | Existing code |
| Local projection | 0.0164 | – | Existing code |
| [dateparser](https://dateparser.readthedocs.io/en/latest/) | 1.07 | – | dateparser 1.5.1, python-dateutil, pytz, regex, tzlocal |
| [spaCy German](https://spacy.io/models/de) | 2.18 | 22 MB | spaCy 3.8.21 + de_core_news_sm 3.8.0 |
| [SBB](https://huggingface.co/SBB/sbb_ner) | 47.3 | 712 MB | PyTorch + Transformers 4.57.6, epoch 7 BERT, cased vocabulary |
| [GLiNEREL 72m](https://huggingface.co/VAGOsolutions/SauerkrautLM-GLiNEREL-72m) | 42.0 dates, 93.8 broad | 150 MB | glinerel-fast 0.1.1 + torch, tokenizers, safetensors, NumPy, huggingface-hub |
| [German temporal GELECTRA](https://huggingface.co/satyaalmasian/temporal_tagger_German_GELECTRA) | 153.7 | 1.34 GB | PyTorch + Transformers 4.57.6 |

For SBB the trial loaded the checkpoint directly using its sorted BIO label order and a case-sensitive tokenizer. The original SBB end-to-end OCR pipeline was outside this test. HeidelTime was excluded from the Python comparison.

## 5. All passage decisions

“Pass” means a correct rejection. “False” means a false hit. “Caption” and “GL” use the strict fallback, as do the other two external methods. The final column shows raw GELECTRA date spans to distinguish recognition from the final local decision.
### Diagnostic

| # | Query | Passage | Expected | Local | Caption | GL | GELECTRA | dateparser | GELECTRA dates |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | Gebäude 12 1961 | Gebäude 12 wurde im Mai 1961 eröffnet. | yes | hit | hit | hit | hit | hit | Mai 1961 |
| 2 | Gebäude 12 1961 | Gebäude 12 wurde am 15. Mai 1961 eröffnet. | yes | miss | hit | hit | hit | hit | 15. Mai 1961 |
| 3 | Gebäude 12 1961 | Am 15. Mai 1961 wurde Gebäude 12 eröffnet. | yes | hit | hit | hit | hit | hit | 15. Mai 1961 |
| 4 | Gebäude 12 1961 | Gebäude 12 wurde am 15.05.1961 eröffnet. | yes | miss | hit | hit | hit | hit | 15.05.1961 |
| 5 | Gebäude 12 1961 | Gebäude 12 fertigte im Mai 1961 insgesamt 1500 Geräte. | yes | miss | miss | miss | miss | miss | Mai 1961 |
| 6 | Gebäude 12 1961 | Gebäude 12 fertigte im Mai 1961 insgesamt 50 Geräte. | yes | hit | hit | hit | hit | hit | Mai 1961 |
| 7 | Kostenstelle 682 1961 | Die Kostenstelle 682 produzierte im Mai 1961 insgesamt 1500 Geräte. | yes | miss | miss | miss | miss | miss | Mai 1961 |
| 8 | Gebäude 12 1961 | 1961 wurde Gebäude 12 eröffnet. | yes | miss | miss | miss | hit | hit | 1961 |
| 9 | Gebäude 12 1961 | Gebäude 12 wurde 1961 eröffnet. | yes | miss | miss | miss | hit | hit | 1961 |
| 10 | Gebäude 12 1961 | Seit 1961 steht Gebäude 12. | yes | miss | miss | miss | hit | hit | 1961 |
| 11 | Gebäude 12 1961 | Geb. 12 im Jahr 1961. | yes | hit | hit | hit | hit | hit | Jahr 1961 |
| 12 | Kostenstelle 682 1961 | KSt. 682 stellte im Mai 1961 insgesamt 50 Geräte her. | yes | hit | hit | hit | hit | hit | Mai 1961 |
| 13 | Kostenstelle 682 1961 | Die Kostenstelle 682 produzierte pro Jahr 1961 Geräte. | no | false | false | false | false | false | Jahr 1961 |
| 14 | Kostenstelle 682 1961 | Die Kostenstelle 682 lieferte 1961 Stück. | no | pass | pass | pass | pass | false | – |
| 15 | Gebäude 12 1961 | Gebäude 12 gewährt Rabatt ab 1961 Stück. | no | pass | pass | pass | pass | false | – |
| 16 | Gebäude 12 1961 | Gebäude 12 befindet sich neben der Kostenstelle 1961. | no | pass | pass | pass | pass | pass | 1961 |
| 17 | Gebäude 12 1961 | Gebäude 12, Telefon 1961. | no | pass | pass | pass | pass | pass | 1961 |
| 18 | Gebäude 12 1961 | Gebäude 12, Inventar Nr. 1961. | no | pass | pass | pass | pass | pass | 1961 |
| 19 | Gebäude 12 1961 | Gebäude 12 im Jahr 1962. | no | pass | pass | pass | pass | pass | Jahr 1962 |
| 20 | Gebäude 12 1961 | Gebäude 12 wird am 15. Mai 1962 eröffnet. | no | pass | pass | pass | pass | pass | 15. Mai 1962 |
| 21 | Kostenstelle 682 1961 | Die Kostenstelle 682 produzierte im Mai 1962 insgesamt 1961 Geräte. | no | pass | pass | pass | pass | pass | Mai 1962 |
| 22 | Kostenstelle 682 1961 | Die Kostenstelle 682 stellte im Jahr 1960 genau 1961 Geräte her. | no | pass | pass | pass | pass | pass | Jahr 1960 |
| 23 | Gebäude 12 1961 | Gebäude 12 wurde im Mai eröffnet. | no | pass | pass | pass | pass | pass | Mai |
| 24 | Gebäude 12 1961 | Im Gebäude 12 steht die Maschine mit der Nummer 1961. | no | pass | pass | pass | pass | pass | 1961 |

### Repository examples

| # | Query | Passage | Expected | Local | Caption | GL | GELECTRA | dateparser | GELECTRA dates |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 25 | Kostenstelle 0412 1965 | Kostenstelle unbekannt | no | pass | pass | pass | pass | pass | – |
| 26 | Kostenstelle 0412 1965 | Kostenstelle 987 im Jahr 1965 | no | pass | pass | pass | pass | pass | Jahr 1965 |
| 27 | Kostenstelle 0412 1965 | Kostenstelle 0412 im Jahr 1984 | no | pass | pass | pass | pass | pass | Jahr 1984 |
| 28 | Kostenstelle 0412 1965 | Kostenstelle 0412 | no | pass | pass | pass | pass | pass | – |
| 29 | Kostenstelle 0412 1965 | KSt. 04128 im Jahr 1965 | no | pass | pass | pass | pass | pass | Jahr 1965 |
| 30 | Kostenstelle 0412 1965 | Kostenstelle 0412/1 im Jahr 1965 | no | pass | pass | pass | pass | pass | Jahr 1965 |
| 31 | Kostenstelle 0412 1965 | Kostenstelle 0412a im Jahr 1965 | no | pass | pass | pass | pass | pass | Jahr 1965 |
| 32 | Kostenstelle 0412 1965 | Kostenstelle 0412 im Jahr 1965/62 | no | pass | pass | pass | pass | pass | Jahr 1965 |
| 33 | Kostenstelle 0412 1965 | Kostenstelle 0412 im Jahr 1965 und 1972 | no | pass | pass | pass | pass | pass | Jahr 1965, 1972 |
| 34 | Kostenstelle 0412 1965 | Kostenstelle 0412 bis 999 im Jahr 1965 | no | pass | pass | pass | pass | pass | Jahr 1965 |
| 35 | Kostenstelle 0412 1965 | Kostenstelle 0412 im Jahr 1965‑62 | no | pass | pass | pass | pass | pass | Jahr 1965 |
| 36 | Kostenstelle 0412 1965 | Kostenstelle 0412 fertigte 1965 Geräte | no | pass | pass | pass | pass | false | – |
| 37 | Kostenstelle 0412 1965 | Kostenstelle 0412 gewährte Rabatt ab 1965 Stück | no | pass | pass | pass | pass | false | – |
| 38 | Kostenstelle 0412 1965 | Kostenstelle 0412, Inventar Nr. 1965 | no | pass | pass | pass | pass | pass | 1965 |
| 39 | Kostenstelle 0412 1965 | Kostenstelle 0412. Getrennt im Jahr 1965. | no | pass | pass | pass | pass | pass | Jahr 1965 |
| 40 | Kostenstelle 0412 1965 | Vorher. KSt. 0412 im Jahr 1965. Danach. | yes | hit | hit | hit | hit | hit | Jahr 1965 |
| 41 | KSt. 682 1961 | KSt. unbekannt | no | pass | pass | pass | pass | pass | – |
| 42 | KSt. 682 1961 | KSt. 987 im Jahr 1961 | no | pass | pass | pass | pass | pass | Jahr 1961 |
| 43 | KSt. 682 1961 | KSt. 682 im Jahr 1984 | no | pass | pass | pass | pass | pass | Jahr 1984 |
| 44 | KSt. 682 1961 | KSt. 682 | no | pass | pass | pass | pass | pass | – |
| 45 | KSt. 682 1961 | Kostenstelle 6828 im Jahr 1961 | no | pass | pass | pass | pass | pass | Jahr 1961 |
| 46 | KSt. 682 1961 | KSt. 682/1 im Jahr 1961 | no | pass | pass | pass | pass | pass | Jahr 1961 |
| 47 | KSt. 682 1961 | KSt. 682a im Jahr 1961 | no | pass | pass | pass | pass | pass | Jahr 1961 |
| 48 | KSt. 682 1961 | KSt. 682 im Jahr 1961/62 | no | pass | pass | pass | pass | pass | Jahr 1961/62 |
| 49 | KSt. 682 1961 | KSt. 682 im Jahr 1961 und 1972 | no | pass | pass | pass | pass | pass | Jahr 1961, 1972 |
| 50 | KSt. 682 1961 | KSt. 682 bis 999 im Jahr 1961 | no | pass | pass | pass | pass | pass | Jahr 1961 |
| 51 | KSt. 682 1961 | KSt. 682 im Jahr 1961‑62 | no | pass | pass | pass | pass | pass | Jahr 1961 |
| 52 | KSt. 682 1961 | KSt. 682 fertigte 1961 Geräte | no | pass | pass | pass | false | false | 1961 |
| 53 | KSt. 682 1961 | KSt. 682 gewährte Rabatt ab 1961 Stück | no | pass | pass | pass | pass | false | – |
| 54 | KSt. 682 1961 | KSt. 682, Inventar Nr. 1961 | no | pass | pass | pass | pass | pass | 1961 |
| 55 | KSt. 682 1961 | KSt. 682. Getrennt im Jahr 1961. | no | pass | pass | pass | pass | pass | Jahr 1961 |
| 56 | KSt. 682 1961 | Vorher. Kostenstelle 682 im Jahr 1961. Danach. | yes | hit | hit | hit | hit | hit | Jahr 1961 |
| 57 | Gebäude 12 1961 | Gebäude unbekannt | no | pass | pass | pass | pass | pass | – |
| 58 | Gebäude 12 1961 | Gebäude 987 im Jahr 1961 | no | pass | pass | pass | pass | pass | Jahr 1961 |
| 59 | Gebäude 12 1961 | Gebäude 12 im Jahr 1984 | no | pass | pass | pass | pass | pass | Jahr 1984 |
| 60 | Gebäude 12 1961 | Gebäude 12 | no | pass | pass | pass | pass | pass | – |
| 61 | Gebäude 12 1961 | Geb. 128 im Jahr 1961 | no | pass | pass | pass | pass | pass | Jahr 1961 |
| 62 | Gebäude 12 1961 | Gebäude 12/1 im Jahr 1961 | no | pass | pass | pass | pass | pass | Jahr 1961 |
| 63 | Gebäude 12 1961 | Gebäude 12a im Jahr 1961 | no | pass | pass | pass | pass | pass | Jahr 1961 |
| 64 | Gebäude 12 1961 | Gebäude 12 im Jahr 1961/62 | no | pass | pass | pass | pass | pass | Jahr 1961/62 |
| 65 | Gebäude 12 1961 | Gebäude 12 im Jahr 1961 und 1972 | no | pass | pass | pass | pass | pass | Jahr 1961, 1972 |
| 66 | Gebäude 12 1961 | Gebäude 12 bis 999 im Jahr 1961 | no | pass | pass | pass | pass | pass | Jahr 1961 |
| 67 | Gebäude 12 1961 | Gebäude 12 im Jahr 1961‑62 | no | pass | pass | pass | pass | pass | Jahr 1961 |
| 68 | Gebäude 12 1961 | Gebäude 12 fertigte 1961 Geräte | no | pass | pass | pass | false | false | 1961 |
| 69 | Gebäude 12 1961 | Gebäude 12 gewährte Rabatt ab 1961 Stück | no | pass | pass | pass | pass | false | – |
| 70 | Gebäude 12 1961 | Gebäude 12, Inventar Nr. 1961 | no | pass | pass | pass | pass | pass | 1961 |
| 71 | Gebäude 12 1961 | Gebäude 12. Getrennt im Jahr 1961. | no | pass | pass | pass | pass | pass | Jahr 1961 |
| 72 | Gebäude 12 1961 | Vorher. Geb. 12 im Jahr 1961. Danach. | yes | hit | hit | hit | hit | hit | Jahr 1961 |

### Follow-up

| # | Query | Passage | Expected | Local | Caption | GL | GELECTRA | dateparser | GELECTRA dates |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 73 | Gebäude 12 1964 | Gebäude 12 wurde am 3. Oktober 1964 abgenommen. | yes | miss | hit | hit | hit | hit | 3. Oktober 1964 |
| 74 | Gebäude 12 1964 | Die Bauarbeiten an Gebäude 12 begannen am 02.03.1964. | yes | miss | hit | hit | hit | hit | 02.03.1964 |
| 75 | Gebäude 12 1964 | Gebäude 12 wurde im März 1964 für 2500 Beschäftigte eröffnet. | yes | miss | miss | miss | miss | miss | März 1964 |
| 76 | Gebäude 12 1964 | Gebäude 12 wurde 1964 erweitert. | yes | miss | miss | miss | hit | hit | 1964 |
| 77 | Gebäude 12 1964 | Seit 1964 ist Gebäude 12 in Betrieb. | yes | miss | miss | miss | hit | hit | 1964 |
| 78 | Gebäude 12 1964 | Der erste Spatenstich für Gebäude 12 erfolgte Ende 1964. | yes | hit | hit | hit | hit | hit | Ende 1964 |
| 79 | Gebäude 12 1964 | Gebäude 12 wurde im Okt. 1964 eröffnet. | yes | miss | miss | miss | hit | miss | Okt. 1964 |
| 80 | Gebäude 12 1964 | Am 4. April 1964 besichtigten 1800 Gäste Gebäude 12. | yes | miss | miss | miss | miss | miss | 4. April 1964 |
| 81 | Gebäude 12 1964 | Gebäude 12 produzierte im März 1963 insgesamt 1964 Geräte. | no | pass | pass | pass | pass | pass | März 1963 |
| 82 | Gebäude 12 1964 | Gebäude 12 lieferte pro Jahr 1964 Stück. | no | false | false | false | false | false | 1964 |
| 83 | Gebäude 12 1964 | Gebäude 12 verzeichnete 1964 Besucher. | no | pass | pass | pass | pass | false | – |
| 84 | Gebäude 12 1964 | Gebäude 12, Durchwahl 1964. | no | pass | pass | pass | pass | pass | 1964 |
| 85 | Gebäude 12 1964 | Gebäude 12 wurde am 3. Oktober 1965 eröffnet. | no | pass | pass | pass | pass | pass | 3. Oktober 1965 |
| 86 | Gebäude 12 1964 | Gebäude 12 wurde 1971 abgerissen. Am 5. März 1964 öffnete Gebäude 14. | no | pass | pass | pass | pass | pass | 1971, 5. März 1964 |
| 87 | Gebäude 12 1964 | Gebäude 12 im März 1964 und 1971. | no | pass | pass | pass | pass | pass | März 1964, 1971 |
| 88 | Gebäude 12 1964 | Gebäude 12 wurde 1971 eröffnet, Gebäude 14 im März 1964. | no | pass | pass | pass | pass | pass | 1971, März 1964 |

**Next decision.** Run the current and conservative local versions on the frozen private misses and an independently labelled sample from the same collections. Compare recovered supporting passages, false relationships, source spans and reviewer workload. Trial one optional mention detector only if unknown names explain meaningful misses.
