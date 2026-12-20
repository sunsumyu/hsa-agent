import json
from pathlib import Path


def rows():
    return json.loads(Path(__file__).with_name("claims.json").read_text(encoding="utf8"))


def reconcile(records):
    details = [r for r in records if r["kind"] == "detail"]
    return len(details), sum(r["cents"] for r in details)


def demo():
    records = rows()
    return sum(r["cents"] for r in records), *reconcile(records)


if __name__ == "__main__":
    print(demo())
