"""Public metrics round-trip using real replay files and an isolated SQL connection."""
import builtins
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_server_collection as fixtures
from tools.HealingRank import RHPS_MODEL_REVISION, axis_group
from tools.THPSConfig import THPS_MODEL_REVISION, get_thps_config


class WebMetricTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.ServerCollectionTests.setUpClass.__func__)
    replay = fixtures.ServerCollectionTests.replay

    def setUp(self):
        self.published = self.server._published_percentiles
        fixtures.ServerCollectionTests.setUp(self)
        root = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.stack.callback(os.chdir, Path.cwd())
        os.chdir(root)
        Path("database/ReplayProStat").mkdir(parents=True)
        self.stack.enter_context(patch.object(self.server, "_atomic_write_statistics", self.real_atomic_writer))
        self.stack.enter_context(patch.object(self.server, "open", builtins.open))

    def test_upload_refresh_query_same_signed_score_and_keep_marginal_out_of_rank(self):
        payload = self.replay(when=fixtures.INITIAL)
        stats = payload["statistics"]
        stats["overall"]["panelHpsRevision"] = 2
        stats["skill"]["general"].update(innerDps=10.25, outerDps=11.75)
        stats["skill"]["healer"].update(rhps=-3, hps=0)
        standard = {**get_thps_config(payload["mapdetail"], payload["boss"]),
                    "modelRevision": THPS_MODEL_REVISION, "hps": -7.25}
        stats["healer"] = {"thps": standard, "thpsCustom": dict(standard, hps=999),
                           "rhpsModelRevision": RHPS_MODEL_REVISION,
                           "table": [{"name": payload["id"], "hps": 0, "rhps": -3}]}
        response = self.client.post("/uploadReplayPro", data={"jdata": json.dumps(payload)}).get_json()
        self.assertEqual(response["result"], "success")
        row = self.cursor.inserted("ReplayProStat")
        for i in (8, 9, 11, 14, 15, 30, *self.server.RANK_ID.values()):
            row[i] = int(row[i])
        for i in self.server.STAT_ID.values():
            row[i] = float(row[i])
        snapshot = self.rank.getPercent([row])
        self.assertFalse(any(any(k in name for k in ("innerDps", "outerDps", "Custom")) for name in snapshot))
        key = f'{row[2]}-835-{row[6]}-{axis_group(row[5], row[6])}-thps-161'
        self.assertEqual((snapshot[key]["num"], json.loads(snapshot[key]["value"])[100]), (1, -7.25))
        query = dict(server=row[0], id=row[1], ids=row[1], map="835", occ=row[2], boss=row[6], gameEdition="161")
        with patch.object(self.server.app, "percent_data", snapshot), patch.object(self.cursor, "fetchall", return_value=[row]):
            for route in ("/getSinglePlayer", "/getMultiPlayer", "/getRank"):
                board = self.client.get(route, query_string={**query, "orderby": "battletime"}).get_json()["result"]
                if route == "/getMultiPlayer":
                    board = board[row[1]]
                if route == "/getRank":
                    result, = board["table"]
                else:
                    result, = board["table"][row[6]]
                    self.assertEqual(board["rank"]["thps"][row[6]]["highest"], 100)
                self.assertEqual((result["hps"], result["rhps"], result["thps"], result["thpsRank"]), (0, -3, -7.25, 100))
                self.assertEqual((result["hpsRevision"], result["rhpsRevision"]), (2, RHPS_MODEL_REVISION))
                self.assertEqual((result["innerDps"], result["outerDps"]), (10.25, 11.75))
            for metric in ("thps", "rhps", "hps"):
                ranked, = self.client.get("/getRank", query_string={**query, "orderby": metric}).get_json()["result"]["table"]
                self.assertEqual(ranked["shortID"], response["shortID"])
                dist, = self.client.get("/getXinfaRank", query_string={**query, "orderby": metric}).get_json()["result"]
                self.assertEqual(dist["value"][100], ranked[metric])
            self.assertEqual(self.client.get("/getRank", query_string={**query, "orderby": "innerDps"}).get_json()["available"], 0)
            # A partial report retains its signed total even if a SQL rank predates the quality marker.
            stats["overall"]["rhpsHealthCoverage"] = "absorbOnly"
            row[self.server.RANK_ID["rhps"]] = 88
            Path(f"database/ReplayProStat/{row[8]}").write_text(json.dumps(stats), encoding="utf-8")
            result, = self.client.get("/getSinglePlayer", query_string=query).get_json()["result"]["table"][row[6]]
            self.assertEqual((result["rhps"], result["rhpsRank"], result["thpsRank"]), (-3, -1, 100))
            for order in ("0", "1"):
                board = self.client.get("/getRank", query_string={**query, "orderby": "rhps", "alltime": order})
                self.assertEqual(board.get_json()["result"]["num"], 0)
            for metric in ("hps", "thps"):
                board = self.client.get("/getRank", query_string={**query, "orderby": metric})
                self.assertEqual(board.get_json()["result"]["num"], 1)

    def test_old_worker_rechecks_published_generation_on_website_query(self):
        key = f'lingsu-835-史朝义-{axis_group("835", "史朝义")}-thps-161'
        fresh = [("14", key, 3, json.dumps([1] * 101))]
        with patch.object(self.server, "_published_percentiles", self.published), \
                patch.object(self.cursor, "fetchone", return_value=("14",), create=True), \
                patch.object(self.cursor, "fetchall", return_value=fresh):
            query = dict(map="835", boss="史朝义", gameEdition="161", orderby="thps")
            entry, = self.client.get("/getXinfaRank", query_string=query).get_json()["result"]
        self.assertEqual((entry["name"], entry["num"], self.server.app.percent_data.edition), ("lingsu", 3, "14"))

    def test_reanalysis_replaces_signed_measurements_at_the_existing_url(self):
        from tools.HealingRank import stored_web_metrics
        payload = self.replay(when=fixtures.INITIAL)
        result = self.server.receiveReplay(payload, self.cursor)
        short_id = result["shortID"]
        path = Path("database/ReplayProStat") / str(short_id)
        own = payload["statistics"]
        axis = {**get_thps_config(payload["mapdetail"], payload["boss"]),
                "modelRevision": THPS_MODEL_REVISION, "hps": -1.5}
        query = (path, payload["mapdetail"], payload["boss"])
        self.assertEqual(stored_web_metrics(*query), (None, 1, 1, None, None))
        own["healer"] = {"thps": axis, "rhpsModelRevision": RHPS_MODEL_REVISION, "table": []}
        own["overall"]["panelHpsRevision"] = 2
        own["skill"]["general"].update(innerDps=3, outerDps=4)
        existing = [(short_id, 1, payload["editionfull"], -1)]
        with patch.object(self.cursor, "fetchall", return_value=existing):
            updated = self.server.receiveReplay(payload, self.cursor)
            self.assertEqual((updated["result"], updated["shortID"]), ("success", short_id))
            self.assertEqual(stored_web_metrics(*query), (-1.5, RHPS_MODEL_REVISION, 2, 3, 4))
            old = self.replay(when=fixtures.INITIAL)
            original = path.read_bytes()
            self.assertEqual(self.server.receiveReplay(old, self.cursor)["result"], "dupid")
            self.assertEqual(path.read_bytes(), original)

    def test_partial_historical_json_keeps_independent_query_fields(self):
        from tools.HealingRank import stored_web_metrics
        path = Path("database/ReplayProStat/1")
        path.write_text(json.dumps({"healer": None, "overall": {"panelHpsRevision": 2},
                                    "skill": {"general": {"innerDps": 0, "outerDps": "missing"}}}), encoding="utf-8")
        self.assertEqual(stored_web_metrics(path, "835", "史朝义"), (None, 1, 2, 0, None))
