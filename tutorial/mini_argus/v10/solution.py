from ..v04.solution import plan
from ..v05.solution import TEMPLATE
from ..v06.solution import public, review
from ..v07.solution import remember
from ..v08.solution import verify


def audit():
    if plan("费用合计") != "total":
        return {"status": "clarify"}
    record = review([TEMPLATE], True)
    memory = set()
    remember(memory, record)
    return public(record)


DEFAULT_INVOICES = (("F1", 1400), ("F1", 1400), ("F2", 700))


def expenses(invoices=DEFAULT_INVOICES):
    amounts = {}
    for invoice_id, cents in invoices:
        if invoice_id in amounts and amounts[invoice_id] != cents:
            raise ValueError("发票金额冲突")
        amounts[invoice_id] = cents
    return sum(amounts.values())


CLAUSES = {"L1": "申请应在十日内提出", "L2": "补正材料应在五日内提交"}


def legal(source="L2", quote="五日内提交", retrieved=("L1", "L2")):
    return verify(source, quote, retrieved, CLAUSES)


PLUGINS = {"医保": audit, "财务": expenses, "法律": legal}


def dispatch(domain):
    if domain not in PLUGINS:
        raise ValueError("未登记的领域")
    return PLUGINS[domain]()


if __name__ == "__main__":
    for name in PLUGINS:
        print(name, dispatch(name))
