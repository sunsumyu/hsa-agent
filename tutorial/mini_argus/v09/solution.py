from time import perf_counter_ns

from ..v04.solution import plan
from ..v05.solution import TEMPLATE
from ..v06.solution import public, review

CASES = [("费用合计", "total"), ("天气", "clarify"), ("再算一次", "clarify")]


def evaluate(decide, cases):
    failures = []
    case_count = 0
    for case_count, (question, expected) in enumerate(cases, 1):
        if decide(question) != expected:
            failures.append(question)
    if case_count == 0:
        raise ValueError("评测集为空")
    return failures


def timed_report():
    start = perf_counter_ns()
    report = public(review([TEMPLATE], True))
    return report, perf_counter_ns() - start


if __name__ == "__main__":
    print(evaluate(plan, CASES))
    print(timed_report())
