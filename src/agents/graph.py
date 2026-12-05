"""LangGraph topology for the independent A3 migration approach."""

from __future__ import annotations

from src.agents.analyzer import analyzer_node
from src.agents.diagnoser import diagnoser_node
from src.agents.migrator import migrator_node
from src.agents.planner import planner_node
from src.agents.retrieval import retrieval_node
from src.agents.state import A3State
from src.agents.validation import validation_node


def build_a3_graph():
    """Compile a bounded graph; its attempt budget is carried in typed state."""
    from langgraph.graph import END, START, StateGraph

    graph = StateGraph(A3State)
    graph.add_node("analyzer", analyzer_node)
    graph.add_node("retrieval", retrieval_node)
    graph.add_node("planner", planner_node)
    graph.add_node("migrator", migrator_node)
    graph.add_node("validator", validation_node)
    graph.add_node("diagnoser", diagnoser_node)

    graph.add_edge(START, "analyzer")
    graph.add_conditional_edges("analyzer", _after_agent, {"continue": "retrieval", "stop": END})
    graph.add_conditional_edges("retrieval", _after_agent, {"continue": "planner", "stop": END})
    graph.add_conditional_edges("planner", _after_agent, {"continue": "migrator", "stop": END})
    graph.add_conditional_edges("migrator", _after_migrator, {"validate": "validator", "stop": END})
    graph.add_conditional_edges("validator", _after_validation, {"diagnose": "diagnoser", "stop": END})
    graph.add_conditional_edges("diagnoser", _after_agent, {"continue": "retrieval", "stop": END})
    return graph.compile()


def _after_agent(state: A3State) -> str:
    return "stop" if state.get("terminal_status") else "continue"


def _after_migrator(state: A3State) -> str:
    return "stop" if state.get("terminal_status") else "validate"


def _after_validation(state: A3State) -> str:
    return "stop" if state.get("terminal_status") else "diagnose"

