from copy import deepcopy
import unittest

from app.domain.allocation import assign, breached, layout
from app.domain.contracts import DEMOS, POLICY, RECORDS, REQUEST
from app.domain.engine import evaluate
from app.domain.workflow import apply


class CartonExposureTests(unittest.TestCase):
    def setUp(self):
        self.rows = deepcopy(RECORDS)
        self.context = {"actor": "demo-viewer", "role": "viewer", "generation": 1}

    def apply(self, command, payload, actor="demo-viewer"):
        output = apply(command, payload, self.rows, POLICY, {**self.context, "actor": actor})
        new = {row["id"]: row for row in output.get("changes", [])}
        self.rows = [new.pop(row["id"], row) for row in self.rows] + list(new.values())
        return output

    def test_demo_quotes_use_whole_pallets(self):
        for request, expected in DEMOS:
            with self.subTest(request=request):
                result = evaluate(request, self.rows, POLICY, self.context)
                self.assertEqual(next(iter(result["items"]), {}).get("id"), expected)
        request = {**REQUEST, "boxes": 95}
        quotes = evaluate(request, self.rows, POLICY, self.context)["items"]
        self.assertEqual([(row["id"], row["pallets"], row["surplus"]) for row in quotes[:2]],
                         [("CT-40", 2, 1), ("CT-50", 1, 5)])

    def test_overbooked_layout_is_rejected(self):
        contaminated = {**POLICY, "surfaces": {"bulk": [["one", 6000, "fill"], ["two", 5000, "lead"]]}}
        with self.assertRaisesRegex(ValueError, "overlapping"):
            layout(contaminated, "bulk")

    def test_storefront_group_is_sticky_and_mutually_exclusive(self):
        choices = {assign(self.rows, f"account-{i}", "bulk", POLICY).experiment for i in range(100)}
        self.assertEqual(choices, {"trial-fill", "trial-lead"})
        before = assign(self.rows, "demo-viewer", "bulk", POLICY)
        after = assign(list(reversed(self.rows)), "demo-viewer", "bulk", POLICY)
        self.assertEqual(before, after)
        self.assertEqual(assign(self.rows, "demo-viewer", "showroom", POLICY).experiment, "trial-showroom")

    def test_malformed_offer_is_quarantined_with_valid_peers(self):
        self.rows.append({**self.rows[0], "id": "CT-corrupt", "pack": 0})
        result = evaluate(REQUEST, self.rows, POLICY, self.context)
        self.assertEqual(result["ignored_offers"], 1)
        self.assertEqual(result["items"][0]["id"], "CT-50")

    def test_site_cutoff_does_not_reallocate_reserved_traffic(self):
        query = {**REQUEST, "boxes": 95}
        self.assertEqual(evaluate(query, self.rows, POLICY, self.context)["items"][0]["id"], "CT-40")
        self.apply("halt_experiment", {"experiment": "trial-fill", "reason": "late replies"})
        result = evaluate(query, self.rows, POLICY, self.context)
        self.assertEqual(result["assignment"]["experiment"], "trial-fill")
        self.assertEqual(result["assignment"]["reason"], "experiment_halted")
        self.assertEqual(result["items"][0]["id"], "CT-50")

        self.assertEqual(assign(self.rows, "demo-viewer", "showroom", POLICY).reason, "assigned")

    def test_exposure_id_is_actor_scoped_and_inputs_are_immutable(self):
        payload = {"request_id": "mail-213", "request": REQUEST}
        first = self.apply("store_impression", payload)
        self.assertEqual(self.apply("store_impression", payload)["changes"], [])
        second = self.apply("store_impression", payload, "demo-other")
        self.assertNotEqual(first["changes"][0]["id"], second["changes"][0]["id"])
        with self.assertRaisesRegex(ValueError, "different quote"):
            self.apply("store_impression", {**payload, "request": dict(REQUEST, boxes=70)})

    def test_receipt_cannot_credit_offer_outside_exposure_or_reverse_outcome(self):
        prior = self.apply("store_impression", {"request_id": "site-7", "request": REQUEST})["response"]
        receipt = {"impression": prior["impression"], "outcome": "accepted"}
        with self.assertRaisesRegex(ValueError, "offered"):
            self.apply("accept_quote_receipt", {**receipt, "offer": "CT-70"})
        receipt["offer"] = prior["offers"][0]
        self.assertTrue(self.apply("accept_quote_receipt", receipt)["response"]["recorded"])
        self.assertFalse(self.apply("accept_quote_receipt", receipt)["response"]["recorded"])
        with self.assertRaisesRegex(ValueError, "terminal"):
            self.apply("accept_quote_receipt", {**receipt, "outcome": "failed"})

    def test_live_receipt_cuts_off_after_two_matched_samples_per_arm(self):
        grouped = {"control": [], "variant": []}
        for index in range(100):
            actor = f"buyer-{index}"
            assignment = assign(self.rows, actor, "bulk", POLICY)
            if assignment.experiment == "trial-fill":
                grouped[assignment.arm].append(actor)
        actions = [(actor, outcome) for arm, outcome in (("control", "accepted"), ("variant", "failed"))
                   for actor in grouped[arm][:2]]
        exposed = [self.apply("store_impression", {"request_id": "a", "request": REQUEST}, actor)["response"]
                   for actor, _ in actions]
        cutoffs = []
        for (_, outcome), row in zip(actions, exposed):
            result = self.apply("accept_quote_receipt", {"impression": row["impression"], "offer": row["offers"][0],
                                                         "outcome": outcome})
            cutoffs.append(result["response"]["cutoff"])
        self.assertEqual(cutoffs, [False, False, False, True])
        self.assertEqual(assign(self.rows, grouped["variant"][0], "bulk", POLICY).reason, "experiment_halted")

    def test_guardrail_denominator_and_baseline_margin(self):
        self.assertFalse(breached({"control": {"accepted": 0, "failed": 2},
                                   "variant": {"accepted": 0, "failed": 3}}, POLICY))
        self.assertTrue(breached({"control": {"accepted": 2, "failed": 0},
                                  "variant": {"accepted": 1, "failed": 1}}, POLICY))
