from ..v01.solution import reconcile, rows


def invoke(action, records):
    if action != "total":
        raise ValueError("未知工具")
    return reconcile(records)


def agent(question, decide, records):
    action = decide(question)
    return invoke(action, records)


if __name__ == "__main__":
    print(agent("合计多少钱", lambda question: "total", rows()))
