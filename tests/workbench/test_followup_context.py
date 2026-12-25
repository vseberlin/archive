"""Verify that shared follow-up lookups preserve independent parent witnesses."""

from django.test import SimpleTestCase

from archive_research.web.research import question_search as baseline
from .test_offline_baseline import fixture_search, row, topic


class FollowupContextTests(SimpleTestCase):
    def test_same_lead_keeps_each_parent_context(self):
        query = "produktion montage schulung"
        a = row("A", "SRS 461 Produktion Montage. Schulung.")
        b = row("B", "Produktion. Montage Schulung SRS 461.")
        c = row("C", "Montage Schulung mit SRS 461.")
        for parents in ([a, b], [b, a], [a]):
            with self.subTest(first=parents[0]["key"], count=len(parents)):
                search = fixture_search({query: parents, '"SRS 461"': [c]})
                result = baseline.run_topic(topic(query), search=search)
                paths = [[n["key"] for n in x["path"]] for x in result["additional"]]
                self.assertEqual(paths, [["B", "C"]] if b in parents else [])
                steps = [step for step in result["trace"] if step["hop"]]
                self.assertEqual(len(steps), 1)
                if b in parents:
                    item = result["additional"][0]
                    self.assertEqual(b["text"][slice(*item["lead"]["span"])], "SRS 461")
                    self.assertEqual(c["text"][slice(*item["path"][-1]["match_span"])], "SRS 461")
                    self.assertEqual(steps[0]["accepted_parent_indexes"], [parents.index(b)])

    def test_shared_terms_from_different_parents_cannot_be_combined(self):
        query = "produktion montage schulung"
        a = row("A", "Produktion Montage SRS 461.")
        b = row("B", "Produktion Schulung SRS 461.")
        c = row("C", "Montage Schulung SRS 461.")
        result = baseline.run_topic(topic(query), search=fixture_search({
            query: [a, b], '"SRS 461"': [c],
        }))
        self.assertEqual([x["key"] for x in result["direct"]], ["A", "B"])
        self.assertEqual(result["additional"], [])
        steps = [step for step in result["trace"] if step["hop"]]
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["screening"], {"outside_question": 1})

    def test_two_valid_parents_and_duplicate_sources_consume_one_slot(self):
        query = "produktion montage schulung"
        a = row("A", "Produktion Montage Schulung SRS 461.")
        b = row("B", "Montage Schulung SRS 461.")
        c = row("C", "Montage Schulung mit SRS 461.")
        duplicate = row("C-copy", c["text"])
        d = row("D", "Montage Schulung am SRS 461.")
        result = baseline.run_topic(topic(query), search=fixture_search({
            query: [a, b], '"SRS 461"': [c, duplicate, d],
        }), identity=lambda row: row["key"].removesuffix("-copy"))
        paths = [[n["key"] for n in x["path"]] for x in result["additional"]]
        self.assertEqual(paths, [["A", "C"], ["A", "D"]])
        steps = [step for step in result["trace"] if step["hop"]]
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["screening"], {"eligible": 2, "duplicate": 1})
        self.assertEqual(steps[0]["accepted_parent_indexes"], [0, 0])

    def test_same_lead_can_be_rechecked_when_context_changes_at_second_hop(self):
        query = "produktion montage schulung"
        a = row("A", "Produktion Montage SRS 461.")
        b = row("B", "Montage Schulung TT 9.")
        c = row("C", "Montage Schulung mit TT 9 und SRS 461.")
        d = row("D", "Montage Schulung SRS 461.")
        result = baseline.run_topic(topic(query), search=fixture_search({
            query: [a, b], '"SRS 461"': [c, d], '"TT 9"': [c],
        }))
        paths = [[n["key"] for n in x["path"]] for x in result["additional"]]
        self.assertEqual(paths, [["B", "C"], ["B", "C", "D"]])
        self.assertEqual([x["hop"] for x in result["additional"]], [1, 2])
        steps = [(x["hop"], x["lead"]) for x in result["trace"] if x["hop"]]
        self.assertEqual(steps, [(1, "SRS 461"), (1, "TT 9"), (2, "SRS 461")])
        self.assertEqual([x["phrase"] for x in result["additional"][-1]["links"]], ["TT 9", "SRS 461"])
