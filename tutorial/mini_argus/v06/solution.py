from ..v01.solution import reconcile
from ..v05.solution import TEMPLATE, approved, query


def review(candidates, consent):
    for sql in candidates[:2]:
        if approved(sql):
            if not consent:
                return {"status": "pending"}
            count, cents = reconcile(query(sql))
            return {"status": "done", "count": count, "cents": cents, "trace": sql}
    return {"status": "blocked"}


def public(record):
    status = record.get("status")
    if status in ("pending", "blocked"):
        return {"status": status}
    if status != "done":
        return {}
    count, cents = record.get("count"), record.get("cents")
    if type(count) is not int or type(cents) is not int or count < 0:
        return {}
    return {"status": "done", "count": count, "cents": cents}


if __name__ == "__main__":
    print(public(review(["SELECT 1", TEMPLATE], True)))
