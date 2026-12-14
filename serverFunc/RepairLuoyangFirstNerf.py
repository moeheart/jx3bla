"""Correct only the one-week gap between the actual and projected Luoyang nerf."""
import argparse
from collections import Counter
import json

import pymysql

from serverFunc.UpdateReplayRank import RANK_ID, _DAILY_MAP_NAMES, connection_settings
from tools.Names import LUOYANG_FIRST_NERF


# 9.0.7 used 2026-12-21 07:00 UTC+8. Records starting then already belong to 162.
PREVIOUS_CUTOFF = 1797807600
SCOPE = "mapdetail IN %s AND gameEdition=%s AND battletime >= %s AND battletime < %s"
PARAMS = (tuple(_DAILY_MAP_NAMES), "161", LUOYANG_FIRST_NERF, PREVIOUS_CUTOFF)
TABLES = ("ActorStat", "ReplayProStat")


def repair(db, *, apply=False):
    """Use a dedicated connection. Close it on return to release the publication lock."""
    report = {"dryRun": not apply, "start": LUOYANG_FIRST_NERF, "endExclusive": PREVIOUS_CUTOFF}
    try:
        cursor = db.cursor()
        cursor.execute("SELECT GET_LOCK('jx3bla.refresh_replay_rank', 0)")
        if cursor.fetchone()[0] != 1:
            raise RuntimeError("Another replay rank refresh is already running")
        cursor.execute("SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES "
                       "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN %s", (TABLES,))
        if {name.lower() for name, engine in cursor.fetchall() if engine == "InnoDB"} != {
                name.lower() for name in TABLES}:
            raise RuntimeError("The repair requires InnoDB for both replay tables")
        for table in TABLES:
            cursor.execute(f"SELECT hash, mapdetail FROM {table} WHERE {SCOPE} ORDER BY hash", PARAMS)
            rows = cursor.fetchall()
            report[table] = {"rows": len(rows), "byMap": dict(Counter(_DAILY_MAP_NAMES[str(m)] for _, m in rows))}
            if not apply:
                continue
            assignments = ["gameEdition=%s"]
            if table == "ReplayProStat":
                # Never transfer a percentile computed against 161 to the new population.
                assignments.extend(f"{metric}Rank=-1" for metric in RANK_ID)
            for start in range(0, len(rows), 500):
                keys = tuple(key for key, _ in rows[start:start + 500])
                cursor.execute(f"UPDATE {table} FORCE INDEX (PRIMARY) SET " + ", ".join(assignments)
                               + " WHERE hash IN %s AND " + SCOPE, ("162", keys, *PARAMS))
                if cursor.rowcount != len(keys):
                    raise RuntimeError(f"{table} changed during correction, rolling back both tables")
        if apply:
            db.commit()
        else:
            db.rollback()
        return report
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Commit the correction. Default is a read-only preview.")
    options = parser.parse_args()
    print(json.dumps(repair(pymysql.connect(**connection_settings()), apply=options.apply),
                     ensure_ascii=False, sort_keys=True))
