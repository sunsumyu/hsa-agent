from ..v03.solution import workflow


def plan(question, previous=None):
    raise NotImplementedError("请按 README 补全 plan")


def run(question, previous=None):
    return workflow().invoke({"action": plan(question, previous)})


if __name__ == "__main__":
    print(run("再算一次", "费用合计"))
