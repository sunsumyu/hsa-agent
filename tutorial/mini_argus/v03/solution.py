from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from ..v02.solution import invoke, rows


class Request(TypedDict):
    action: str


class State(Request, total=False):
    result: tuple[int, int]


def route(state):
    return "execute" if state["action"] == "total" else END


def workflow():
    graph = StateGraph(State, input_schema=Request)
    graph.add_node("execute", lambda s: {"result": invoke(s["action"], rows())})
    graph.add_conditional_edges(START, route, ["execute", END])
    graph.add_edge("execute", END)
    return graph.compile()


if __name__ == "__main__":
    print(workflow().invoke({"action": "total"}))
