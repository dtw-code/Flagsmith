from langgraph.graph import END, START, StateGraph

from .nodes import (bootstrap_clients, discover_experiments, fetch_experiment, init_run, narrate,
                    render_report, select_next)
from .state import GraphState


def after_bootstrap(state):
    return "discover_experiments" if state.get("tools_ok") else "render_report"


def after_discover(state):
    return "select_next" if state.get("queue") else "render_report"


def after_select(state):
    return "fetch_experiment" if state.get("current_id") is not None else "render_report"


def after_report(state):
    return "narrate" if state.get("narrate") else END


def build_graph():
    g = StateGraph(GraphState)
    for name, fn in [("init_run", init_run), ("bootstrap_clients", bootstrap_clients),
                     ("discover_experiments", discover_experiments), ("select_next", select_next),
                     ("fetch_experiment", fetch_experiment), ("render_report", render_report),
                     ("narrate", narrate)]:
        g.add_node(name, fn)
    g.add_edge(START, "init_run")
    g.add_edge("init_run", "bootstrap_clients")
    g.add_conditional_edges("bootstrap_clients", after_bootstrap, ["discover_experiments", "render_report"])
    g.add_conditional_edges("discover_experiments", after_discover, ["select_next", "render_report"])
    g.add_conditional_edges("select_next", after_select, ["fetch_experiment", "render_report"])
    g.add_edge("fetch_experiment", "select_next")
    g.add_conditional_edges("render_report", after_report, ["narrate", END])
    g.add_edge("narrate", END)
    return g.compile()
