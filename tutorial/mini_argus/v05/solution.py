import sqlite3
from contextlib import closing

import sqlglot
from sqlglot.errors import SqlglotError

from ..v01.solution import rows
from ..v04.solution import plan

TEMPLATE = "SELECT id, kind, cents FROM claims WHERE kind = 'detail'"


def approved(candidate):
    try:
        trees = sqlglot.parse(candidate, read="sqlite")
    except SqlglotError:
        return False
    return trees == [sqlglot.parse_one(TEMPLATE, read="sqlite")]


def query(candidate):
    if not approved(candidate):
        raise ValueError("查询不符合已登记的业务口径")
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE claims(id TEXT, kind TEXT, cents INTEGER)")
        db.executemany("INSERT INTO claims VALUES (:id, :kind, :cents)", rows())
        return [dict(r) for r in db.execute(TEMPLATE)]


def generate(question):
    return TEMPLATE if plan(question) == "total" else None


if __name__ == "__main__":
    print(len(query(generate("费用合计"))))
