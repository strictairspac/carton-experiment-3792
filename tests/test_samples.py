import json
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from app.access import Actor
from app.domain.contracts import POLICY, RECORDS
from app.errors import BusinessError, Conflict, Forbidden, Missing
from tests.support import CatalogCase, PUBLISHER, VIEWER

DUTY_ONE = Actor("duty-one", "editor")
DUTY_TWO = Actor("duty-two", "publisher")
EDITOR = Actor("sample-desk", "editor")


class SampleSheetTests(CatalogCase):
    def setUp(self):
        super().setUp()
        self.generation = self.seed()

    def preview(self, payload=None, actor=EDITOR):
        return self.catalog.sample_sheet(actor, payload or {})

    def sign(self, payload, key, actor=DUTY_TWO):
        return self.catalog.sign_sample_sheet(actor, payload, key)

    def reprice(self, paper="CT-50", price=20000, expected=None):
        record = next(row for row in RECORDS if row["id"] == paper)
        self.edit("ingest", {"events": [{"id": paper, "sequence": 2,
                                        "record": {**record, "price": price}}]}, "reprice-ingest")
        return self.edit("publish", {"expected_generation": expected or self.generation,
                                     "revision": 1}, "reprice-publish")["generation"]

    def test_each_household_gets_its_own_first_choice(self):
        sheet = self.preview()
        self.assertEqual(sheet["household_count"], 96)
        self.assertEqual(sheet["tally"], {"CT-50": 56, "CT-86": 40})
        self.assertEqual(sheet["focus_count"], 56)
        self.assertEqual(sheet["ct50_samples"], 56)
        self.assertEqual(len({line["household"] for line in sheet["lines"]}), 96)
        self.assertEqual({line["paper"] for line in sheet["lines"]}, {"CT-50", "CT-86"})
        # Every line is that household's own first choice, not one operator's route.
        by_household = {line["household"]: line for line in sheet["lines"]}
        self.assertEqual(by_household["buyer-0"]["paper"], "CT-50")
        self.assertEqual(by_household["buyer-1"]["paper"], "CT-86")
        self.assertEqual(sheet["papers"]["buyer-95"], "CT-50")
        self.assertEqual({line["arm"] for line in sheet["lines"]}, {"control", "variant"})

    def test_cut_advice_states_ship_day_and_waste(self):
        advice = self.preview()["advice"]
        self.assertEqual(advice["focus_paper"], "CT-50")
        self.assertEqual(advice["focus_first_choices"], 56)
        self.assertEqual(advice["potential_waste"], 56)
        self.assertEqual(advice["replacement_if_repriced"], {"CT-86": 56})
        self.assertEqual(advice["cut_now"]["ship_day"], "today")
        self.assertEqual(advice["cut_now"]["pieces"], 56)
        self.assertEqual(advice["cut_now"]["wasted_if_repriced"], 56)
        self.assertEqual(advice["wait_for_price"]["ship_day"], "tomorrow")
        self.assertEqual(advice["wait_for_price"]["wasted_if_repriced"], 0)
        self.assertEqual(advice["recommendation"], "wait_for_price")
        urgent = self.preview({"today": "2026-12-11", "must_ship_today": True})["advice"]
        self.assertEqual(urgent["recommendation"], "cut_now")
        self.assertEqual(urgent["cut_now"]["ship_date"], "2026-12-11")

    def test_explicit_new_price_recomputes_waste(self):
        sheet = self.preview({"new_price": 20000})
        self.assertEqual(sheet["focus_count"], 56)
        self.assertEqual(sheet["advice"]["potential_waste"], 56)
        self.assertEqual(sheet["advice"]["replacement_if_repriced"], {"CT-86": 56})
        flat = self.preview({"new_price": 15500})
        self.assertEqual(flat["advice"]["potential_waste"], 0)

    def test_retry_signs_once_and_keeps_original_papers_after_reprice(self):
        sheet = self.preview()
        first = self.sign({"sheet_id": sheet["sheet_id"]}, "handover")
        self.assertTrue(first["recorded"])
        self.assertTrue(first["signed"])
        self.assertEqual(first["signed_by"], DUTY_TWO.name)
        # A different duty officer retrying the same sheet does not sign twice.
        second = self.sign({"sheet_id": sheet["sheet_id"]}, "handover", DUTY_ONE)
        self.assertFalse(second["recorded"])
        self.assertEqual(second["signed_by"], DUTY_TWO.name)
        self.reprice(expected=self.generation)
        stored = self.catalog.sample_sheets(DUTY_TWO, {"sheet_id": sheet["sheet_id"]})
        self.assertEqual(stored["generation"], sheet["generation"])
        self.assertEqual(stored["papers"]["buyer-0"], "CT-50")
        self.assertEqual(stored["tally"], {"CT-50": 56, "CT-86": 40})
        self.assertTrue(stored["signed"])

    def test_pending_sheet_can_be_signed_after_catalog_switch(self):
        sheet = self.preview()
        self.reprice()
        signed = self.sign({"sheet_id": sheet["sheet_id"]}, "later")
        self.assertTrue(signed["recorded"])
        self.assertEqual(signed["generation"], sheet["generation"])
        self.assertEqual(signed["tally"], {"CT-50": 56, "CT-86": 40})
        fresh = self.preview()
        self.assertNotEqual(fresh["sheet_id"], sheet["sheet_id"])
        self.assertEqual(fresh["tally"], {"CT-86": 96})

    def test_sheet_id_must_match_its_pinned_version(self):
        sheet = self.preview()
        with self.assertRaises(Conflict):
            self.sign({"sheet_id": sheet["sheet_id"], "households": ["buyer-0"]}, "tamper")
        with self.assertRaises(BusinessError):
            self.sign({"sheet_id": "sheet-nope"}, "bad-id")
        with self.assertRaises(Missing):
            self.catalog.sample_sheets(DUTY_TWO, {"sheet_id": "sheet-" + "0" * 32})

    def test_concurrent_handover_signs_once(self):
        sheet = self.preview()
        gate = Barrier(2)

        def sign(actor_name, key):
            gate.wait(timeout=5)
            return self.catalog.sign_sample_sheet(Actor(actor_name, "publisher"),
                                                  {"sheet_id": sheet["sheet_id"]}, key)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda pair: sign(*pair),
                                    [("duty-a", "shift-a"), ("duty-b", "shift-b")]))
        self.assertEqual(sorted(result["recorded"] for result in results), [False, True])
        stored = self.catalog.sample_sheets(DUTY_TWO, {"sheet_id": sheet["sheet_id"]})
        self.assertEqual(stored["lines"], sheet["lines"])

    def test_preview_to_signed_is_under_250ms(self):
        started = time.perf_counter()
        sheet = self.preview()
        signed = self.sign({"sheet_id": sheet["sheet_id"]}, "timed")
        elapsed_ms = (time.perf_counter() - started) * 1000
        self.assertTrue(signed["recorded"])
        self.assertEqual(signed["household_count"], 96)
        self.assertLess(elapsed_ms, 250)

    def test_viewer_cannot_prepare_or_sign_sheets(self):
        with self.assertRaises(Forbidden):
            self.preview(actor=VIEWER)
        with self.assertRaises(Forbidden):
            self.sign({}, "viewer-key", actor=VIEWER)

    def test_household_definition_is_validated_and_pinned(self):
        custom = self.preview({"households": ["shop-7", "shop-9"], "board": "eb", "boxes": 100})
        self.assertEqual(custom["household_count"], 2)
        self.assertEqual(set(custom["papers"]), {"shop-7", "shop-9"})
        for bad in ({"households": ["shop-7", "shop-7"]},
                    {"households": []},
                    {"households": ["bad\nnewline"]},
                    {"count": 0},
                    {"boxes": 0}):
            with self.subTest(bad=bad), self.assertRaises(BusinessError):
                self.preview(bad)
        listed = self.catalog.sample_sheets(EDITOR)["sheets"]
        self.assertEqual([entry["sheet_id"] for entry in listed], [custom["sheet_id"]])
        self.assertFalse(listed[0]["signed"])
