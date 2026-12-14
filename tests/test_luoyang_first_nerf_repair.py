"""Run the repair predicates and transaction against a small isolated SQL fixture."""
import sqlite3
import unittest
from unittest.mock import Mock

from serverFunc.RepairLuoyangFirstNerf import RANK_ID, TABLES, repair


class RepairTests(unittest.TestCase):
    def setUp(self):
        db = self.sql = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        self.db = Mock()
        self.db.commit.side_effect = db.commit
        self.db.rollback.side_effect = db.rollback
        self.cursor = self.db.cursor.return_value
        self.cursor.execute.side_effect = self.execute
        self.lock = 1
        self.engine = "InnoDB"
        self.rank_fields = [metric + "Rank" for metric in RANK_ID]
        for table in TABLES:
            columns = ["hash TEXT PRIMARY KEY", "mapdetail TEXT", "gameEdition TEXT", "battletime INT", "score INT"]
            if table == "ReplayProStat":
                columns.extend(f"{field} INT DEFAULT 88" for field in self.rank_fields)
            db.execute(f"CREATE TABLE {table} ({','.join(columns)})")
            db.executemany(f"INSERT INTO {table} (hash,mapdetail,gameEdition,battletime,score) VALUES (?,?,?,?,95)", [
                ("before", "835", "161", 1797202799), ("start", "828", "161", 1797202800),
                ("after", "25人普通洛阳之战", "161", 1797202801),
                ("last", "25人英雄洛陽之戰", "161", 1797807599),
                ("outside", "835", "161", 1797807600), ("other", "794", "161", 1797202800),
                ("done", "836", "162", 1797202800), ("test", "835", "160", 1797202800)])
        db.commit()

    def execute(self, statement, params=()):
        # Adapt MySQL's advisory lock, catalog, index hint and tuple bindings to SQLite.
        if "GET_LOCK" in statement:
            self.cursor.fetchone.return_value = (self.lock,)
            return
        if "information_schema" in statement:
            self.cursor.fetchall.return_value = [(table, self.engine) for table in TABLES]
            return
        statement = statement.replace(" FORCE INDEX (PRIMARY)", "")
        args = []
        for value in params:
            if isinstance(value, tuple):
                statement = statement.replace("%s", "(" + ",".join("?" for _ in value) + ")", 1)
                args.extend(value)
            else:
                statement = statement.replace("%s", "?", 1)
                args.append(value)
        cursor = self.sql.execute(statement, args)
        self.cursor.fetchall.return_value = cursor.fetchall()
        self.cursor.rowcount = cursor.rowcount

    def test_preview_apply_and_rerun(self):
        preview = repair(self.db)
        self.assertTrue(preview["dryRun"])
        self.assertTrue(all(call.args[0].startswith("SELECT") for call in self.cursor.execute.call_args_list))
        self.db.commit.assert_not_called()
        result = repair(self.db, apply=True)
        self.db.commit.assert_called_once()
        for table in TABLES:
            self.assertEqual(result[table], {"rows": 3, "byMap": {"828": 1, "835": 1, "836": 1}})
            self.assertEqual(result[table], preview[table])
            for key, _, edition, _, score, *ranks in self.sql.execute(f"SELECT * FROM {table}"):
                moved = key in ("start", "after", "last")
                self.assertEqual(edition, "162" if moved or key == "done" else "160" if key == "test" else "161")
                self.assertEqual(score, 95)
                if table == "ReplayProStat":
                    self.assertEqual(ranks, [-1 if moved else 88] * len(RANK_ID))
        again = repair(self.db, apply=True)
        self.assertTrue(all(again[table]["rows"] == 0 for table in TABLES))

    def test_mismatched_count_rolls_back_both_tables(self):
        def race(statement, params=()):
            self.execute(statement, params)
            if statement.startswith("UPDATE ReplayProStat"):
                self.cursor.rowcount -= 1
        self.cursor.execute.side_effect = race
        with self.assertRaisesRegex(RuntimeError, "changed during correction"):
            repair(self.db, apply=True)
        self.db.commit.assert_not_called()
        self.db.rollback.assert_called_once()
        self.db.close.assert_called_once()
        for table in TABLES:
            self.assertEqual(self.sql.execute(f"SELECT gameEdition FROM {table} WHERE hash='start'").fetchone(), ("161",))

    def test_refuses_busy_or_nontransactional_database(self):
        for self.lock, self.engine, reason in ((0, "InnoDB", "already running"), (1, "MyISAM", "InnoDB")):
            with self.assertRaisesRegex(RuntimeError, reason):
                repair(self.db, apply=True)
        self.db.commit.assert_not_called()
        self.assertTrue(all(call.args[0].startswith("SELECT") for call in self.cursor.execute.call_args_list))
