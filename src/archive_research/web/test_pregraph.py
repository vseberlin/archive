"""Pre-graph regressions using isolated source fixtures and a disposable review journal."""
import copy
from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .test_review_fixtures import _fixtures
from archive_research.workbench_inputs import _key
from archive_research.web.history import caption_review, study_findings
from archive_research.web.history.workbench_reviews import ReviewStore
from archive_research.web.research import photo_leads, photo_study, photo_suggestions, wf_directory
from archive_research.web.search import archive_search, text_evidence, visual_context, workbench_records


class PairChecks(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = ReviewStore(Path(folder.name))
        self.photo, template, _, _, self.line = _fixtures()
        self.photo["digest"] = "2" * 64
        self.photo["payload"]["metadata"].update(
            inventory="TFA-1", title="Elektronenröhre",
            description="Röhrenaufbau Glimmerfertigung", record_key="TFA-1")
        self.case = photo_study._photo_case(self.photo)
        self.line.update(digest="3" * 64, text="Abteilung: SRS 461. Röhrenaufbau Glimmerfertigung.")
        self.line["page"]["digest"] = "4" * 64
        self.crops = {}
        for n in range(50):
            name = "probe-" + str(n)
            key = _key("wf-sender", "region", "wf-figure", name)
            crop = copy.deepcopy(template)
            crop.update(key=key, digest=sha256(key.encode()).hexdigest(),
                        page=self.line["page"], captions=[self.line])
            crop["payload"].update(crop_key=name, caption_candidates=["line1"])
            crop["payload"]["crop"].update(member=f"views/{name}.png",
                                             member_sha256=crop["digest"])
            self.crops[key] = crop
        self.first, *_, self.last = self.crops.values()
        self.enterContext(patch.object(caption_review, "configured_store", return_value=self.store))
        self.enterContext(patch.object(workbench_records, "get_photo",
                                       side_effect={self.photo["key"]: self.photo}.get))
        self.enterContext(patch.object(workbench_records, "get_crop", side_effect=self.crops.get))
        self.enterContext(patch.object(workbench_records, "get_passage",
                                       side_effect={self.line["key"]: self.line}.get))

    def decide(self, crop, status):
        old = self.store.match(self.photo, crop)
        self.store.save_match(self.photo, crop, binding=old["binding"], revision=old["revision"],
                              status=status, reason="fixture", author="reviewer")

    def decide_line(self, role, text=None):
        state = self.store.line(self.first, self.line)
        self.store.save_line(self.first, self.line, binding=state["binding"],
                             relationship_revision=state["relationship"]["revision"],
                             transcription_revision=state["transcription"]["revision"],
                             role=role, text=text, author="reviewer")

    def resolve(self, crop):
        return photo_study.current_evidence(self.case)(crop["key"])

    def leads(self):
        item = self.resolve(self.first)
        photo_leads.annotate([item])
        return {lead["term"] for lead in item["leads"]}

    def test_all_pair_counts_and_changed_source(self):
        for n, crop in enumerate(self.crops.values(), 1):
            if n == 1:
                self.assertFalse(self.resolve(crop)["confirmedPrint"])
            self.decide(crop, "accepted")
            if n in (1, 20, 21, 50):
                resolve = photo_study.current_evidence(self.case)
                self.assertEqual(sum(resolve(k)["confirmedPrint"] for k in self.crops), n)
        key = self.last["key"]
        before = self.resolve(self.last)
        saved = study_findings.change(
            self.case, [], dict(action="link", key=key, bindings={key: before["revision"]},
                                meanings={"Vergleichsmaterial": "open"}),
            {key: before, self.photo["key"]: photo_study.evidence(self.photo["key"])})
        self.last["digest"] = "e" * 64
        sources = study_findings.load_sources(self.case, saved["state"], photo_study.current_evidence(self.case))
        self.assertTrue(sources[key]["stale"])

    def test_proposed_line_is_tentative_and_noncaption_roles_supply_no_leads(self):
        self.decide(self.first, "accepted")
        item = self.resolve(self.first)
        photo_leads.annotate([item])
        self.assertTrue(item["leads"])
        self.assertTrue(all(x["unchecked"] and not x["asserted"] for x in item["leads"]))
        for role in ("heading", "context", "unrelated", "unsure"):
            self.decide_line(role)
            self.assertFalse(self.leads())
            self.assertIn("SRS 461", self.resolve(self.first)["text"])

    def test_presentation_is_independent_of_binding_and_changed_reading_invalidates_it(self):
        self.decide(self.first, "accepted")
        self.decide_line("caption", "TT 1")
        before = self.resolve(self.first)
        with patch.dict(caption_review.MATCHES, accepted="Translated"), patch.object(photo_study, "_url", return_value="/other"):
            self.assertEqual(self.resolve(self.first)["revision"], before["revision"])
        self.decide_line("caption", "TT 2")
        self.assertNotEqual(self.resolve(self.first)["revision"], before["revision"])

    def test_rejected_reprint_is_visible_without_caption_leads(self):
        self.decide(self.first, "rejected")
        self.decide_line("caption", "Abteilung: TT 9")
        hit = dict(key=self.first["key"], dino=1, evidence={}, compare="/fixture/")
        with (patch.object(archive_search, "coverage", return_value=[dict(unit="wf-sender", views=1)]),
              patch.object(photo_study.reproduction_search, "_results", return_value=dict(hits=[hit], missing=[]))):
            item, = photo_study.discovery(self.case, "Abdruck", "")["items"]
        self.assertTrue(item["rejected"])
        self.assertFalse(item["leads"])
        self.assertEqual(item["review"], "Kein Abdruck")

    def test_shared_reading_matters_only_for_related_lines(self):
        self.decide_line("unrelated")
        before = self.resolve(self.first)
        other = self.store.line(self.last, self.line)
        self.store.save_line(self.last, self.line, binding=other["binding"],
                             relationship_revision=0, transcription_revision=0, role="caption",
                             text="Abteilung: TT 9", author="reviewer")
        self.assertEqual(self.resolve(self.first)["revision"], before["revision"])
        self.assertFalse(self.leads())
        self.assertEqual(self.resolve(self.last)["reviewed"], "Abteilung: TT 9")

    def test_corrected_caption_supplies_corrected_code(self):
        self.decide(self.first, "accepted")
        self.decide_line("caption", "Abteilung: TT 9")
        self.assertIn("TT 9", self.leads())
        self.assertNotIn("SRS 461", self.leads())

    def test_accepted_print_does_not_validate_unrelated_line(self):
        self.decide(self.first, "accepted")
        self.decide_line("unrelated")
        self.assertNotIn("SRS 461", self.leads())

    def test_rejected_print_is_labelled_when_resolved(self):
        self.decide(self.first, "rejected")
        self.assertEqual(self.resolve(self.first).get("review"), caption_review.MATCHES["rejected"])

    def test_accepted_pair_outside_display_limit_is_still_accepted(self):
        for crop in self.crops.values():
            self.decide(crop, "accepted")
        self.assertTrue(self.resolve(self.last).get("confirmedPrint"))

    def test_other_decision_cannot_invalidate_unchanged_citation(self):
        for crop in self.crops.values():
            self.decide(crop, "accepted")
        key = self.last["key"]
        before = self.resolve(self.last)
        saved = study_findings.change(
            self.case, [], dict(action="link", key=key, bindings={key: before["revision"]},
                                meanings={"Vergleichsmaterial": "open"}),
            {key: before, self.photo["key"]: photo_study.evidence(self.photo["key"])})
        self.decide(self.first, "rejected")
        reopened = study_findings.load_sources(
            self.case, saved["state"], photo_study.current_evidence(self.case))
        self.assertFalse(reopened[key].get("stale", False))

    def test_unreviewed_legacy_binding_and_subsequent_rejection(self):
        old = [self.first['digest'], self.first['page']['digest'], self.line['digest'], {}]
        revision = sha256(study_findings.line(old)).hexdigest()
        self.assertEqual(self.resolve(self.first)['revision'], revision)
        self.decide(self.first, 'rejected')
        self.assertNotEqual(self.resolve(self.first)['revision'], revision)

    def test_positive_and_negative_visual_evidence_in_both_directions(self):
        photo = dict(unit='tfa', target_revision=self.photo['digest'],
                     payload=dict(image_role='photo', object_key=self.photo['key']))
        crop = dict(unit='wf-sender', target_revision=self.first['digest'],
                    payload=dict(image_role='newspaper-crop', region_key=self.first['key'],
                                 source=self.first['payload']['source']))
        records = {r['key']: r for r in (self.photo, self.first, self.line, self.line['page'])}
        records[self.first['key']] = {k:v for k,v in self.first.items() if k not in ('page','captions')}
        records[self.line['key']] = {k:v for k,v in self.line.items() if k != 'page'}
        self.enterContext(patch.object(visual_context, '_lookup',
                                      side_effect=lambda keys: {k:records[k] for k in keys if k in records}))
        self.enterContext(patch.object(wf_directory, 'snapshot', return_value=None))

        def check(expected):
            for seed, other in ((photo, crop), (crop, photo)):
                candidate = copy.deepcopy(other)
                visual_context.corroborate(seed, [candidate])
                self.assertEqual(bool(candidate.get('context_reason')), expected)

        check(True)
        self.decide_line('caption', 'Anderer Inhalt')
        check(False)
        self.decide_line('caption', 'Glimmerfertigung Röhrenaufbau')
        check(True)
        self.decide(self.first, 'rejected')
        check(False)

    def test_unrelated_caption_cannot_boost_visual_ranking(self):
        self.decide(self.first, "accepted")
        self.decide_line("unrelated")
        seed = dict(unit="tfa", target_revision=self.photo["digest"],
                    payload=dict(image_role="photo", object_key=self.photo["key"]))
        candidate = dict(unit="wf-sender", target_revision=self.first["digest"],
                         payload=dict(image_role="newspaper-crop", region_key=self.first["key"],
                                      source=self.first["payload"]["source"]))
        records = {r["key"]: r for r in (self.photo, self.first, self.line)}
        with patch.object(visual_context, "_lookup",
                          side_effect=lambda keys: {k: records[k] for k in keys if k in records}):
            visual_context.corroborate(seed, [candidate])
        self.assertFalse(candidate.get("context_reason"))


class SuggestionChecks(unittest.TestCase):
    def setUp(self):
        self.rows = {}
        self.seed = self.add("seed", "Quarzresonator", "8" * 64)
        self.case = photo_study._photo_case(self.rows[self.seed])
        self.enterContext(patch.object(workbench_records, "get_photo", side_effect=self.rows.get))
        self.enterContext(patch.object(archive_search, "lookup", side_effect=self.rows.get))
        self.enterContext(patch.object(archive_search, "related_images", return_value=[]))
        self.enterContext(patch.object(caption_review, "configured_store", return_value=None))
        self.enterContext(patch.object(photo_suggestions, "_photo_ocr", return_value=[]))
        self.enterContext(patch.object(photo_suggestions.transaction, "atomic", side_effect=lambda **kw: nullcontext()))
        self.enterContext(patch.object(photo_suggestions.vocabulary, "suggestions", return_value=[]))
        self.enterContext(patch.object(photo_suggestions.description_leads, "panel", return_value={
            "candidates": [dict(role="Textanfang", phrase="Quarzresonator")]}))
        self.enterContext(patch.object(archive_search, "text_hits", side_effect=self.ranked))

    def add(self, name, text, digest):
        key = _key("tfa", "catalogue.objects", name)
        meta = dict(record_key=name, inventory=name, master_relative_path=f"masters/{name}.tif",
                    master_sha256=digest, title=text, description=text)
        self.rows[key] = dict(key=key, unit="tfa", kind="catalogue.objects", text=text,
                              payload={"metadata": meta}, digest=digest, revision_hash=digest)
        return key

    def ranked(self, query, limit=40, exclude=None, **options):
        # The real term and proximity checks run in photo_suggestions._hits.
        rows = [r for r in self.rows.values() if not exclude or not exclude(r)]
        return [archive_search.describe(copy.deepcopy(r), query) for r in rows[:limit]]

    def test_exact_seed_copy_cannot_count_as_another_source(self):
        alias = self.add("copy", "Quarzresonator", "8" * 64)
        peer = self.add("peer", "Quarzresonator", "9" * 64)
        data = photo_study.discovery(self.case, "Lokal", "compare")
        ids = {x["id"] for x in data["items"]}
        self.assertIn(peer, ids)
        self.assertNotIn(alias, ids)

    def test_ignored_source_cannot_launch_follow_up(self):
        key = self.add("ignore", "Quarzresonator SRS 461", "1" * 64)
        for i in range(2, 6):
            self.add(str(i), "Quarzresonator Material", str(i) * 64)
        state = study_findings.initial()
        state["ignored"][key] = dict(revision=self.rows[key]["digest"])
        result = photo_study.discovery(self.case, "Lokal", "compare", state=state)
        self.assertNotIn(key, {i["id"] for i in result["items"]})
        self.assertNotIn("SRS 461", result["terms"])
        self.assertEqual(len(result["items"]), 3)


class TextChecks(unittest.TestCase):
    def test_namesakes_survive(self):
        self.assertEqual(
            wf_directory.mentions("Hans Müller und Karl Müller diskutierten.", "", {"müller"}),
            ["Hans Müller", "Karl Müller"])

    def test_variant_spelling(self):
        self.assertEqual(set(text_evidence.code_forms(text_evidence.full_code("Z 573 S"))),
                         {"Z573S", "Z 573S", "Z573 S", "Z 573 S"})

    def test_organisation_and_year_are_not_a_single_equipment_code(self):
        self.assertFalse(text_evidence.code_queries("WF 1949"))
        self.assertFalse(text_evidence.code_queries("wf 1949"))
