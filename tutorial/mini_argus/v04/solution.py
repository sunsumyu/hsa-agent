from ..v03.solution import workflow


def plan(question, previous=None):
    if question == "费用合计" or (question == "再算一次" and previous == "费用合计"):
        return "total"
    return "clarify"


def run(question, previous=None):
    return workflow().invoke({"action": plan(question, previous)})


if __name__ == "__main__":
    print(run("再算一次", "费用合计"))
