"""Count whole-file GETs and range responses in JX3BLA's dedicated nginx logs."""
import argparse
import gzip
import json
from pathlib import Path
import re


_EXE = re.compile(r"j3jz(?:-[0-9]+\.[0-9]+\.[0-9]+)?\.exe")


def summarize(lines):
    files = {}
    malformed = 0
    for line in lines:
        try:
            row = json.loads(line)
            name = row["file"]
            if not _EXE.fullmatch(name):
                raise ValueError("Unknown installer")
            if row["method"] != "GET":
                continue
            status = row["status"]
            if status == 200:
                complete = (row["completion"] == "OK" and row["sent"] > 0 and
                            str(row["sent"]) == row["length"])
                key = "complete" if complete else "incomplete"
            elif status == 206:
                key = "rangeResponses"
            elif status == 429:
                key = "busy"
            else:
                continue
        except (KeyError, TypeError, ValueError):
            malformed += 1
            continue
        counts = files.setdefault(name, dict(complete=0, incomplete=0, rangeResponses=0, busy=0))
        counts[key] += 1
    return {"files": files, "malformed": malformed}


def _read_logs(paths):
    for path in paths:
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rb") as stream:
            yield from stream


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", type=Path, nargs="+", help="Non-overlapping log files, plain or .gz")
    args = parser.parse_args()
    paths = dict.fromkeys(path.resolve() for path in args.logs)
    print(json.dumps(summarize(_read_logs(paths)), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
