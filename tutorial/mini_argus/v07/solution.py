from ..v05.solution import TEMPLATE, approved

DOCS = {"A": "金额只累计明细行", "B": "数量表示盒数"}


def remember(memory, record):
    sql = record.get("trace")
    if record.get("status") == "done" and sql and approved(sql):
        memory.add(TEMPLATE)


def fuse(*lists):
    scores = {}
    for ranking in lists:
        for rank, doc in enumerate(dict.fromkeys(ranking), 1):
            if doc in DOCS:
                scores[doc] = scores.get(doc, 0) + 1 / (60 + rank)
    return sorted(scores, key=scores.get, reverse=True)


if __name__ == "__main__":
    print(fuse(["B", "A"], ["A"]))
