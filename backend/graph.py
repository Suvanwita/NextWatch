from __future__ import annotations

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from backend.nodes import (
    fetch_omdb_wildcards,
    fetch_watchlist,
    fetch_web_candidates,
    parse_intent_and_filters,
    rank_and_shortlist,
    route_after_verification,
    verify_and_score,
    write_hooks_and_reply,
)
from backend.state import WatchState


def build_watch_graph():
    builder = StateGraph(WatchState)

    # 1. Intent & strict filter parsing
    builder.add_node("parse_intent_and_filters", parse_intent_and_filters)

    # 2. Parallel fan-out source fetchers (disjoint state keys)
    builder.add_node("fetch_watchlist", fetch_watchlist)
    builder.add_node("fetch_omdb_wildcards", fetch_omdb_wildcards)
    builder.add_node("fetch_web_candidates", fetch_web_candidates)

    # 3. Fan-in ranking & shortlisting (reused on retry)
    builder.add_node("rank_and_shortlist", rank_and_shortlist)

    # 4. Parallel OMDb verification & contrast selection
    builder.add_node("verify_and_score", verify_and_score)

    # 5. Final hook & concierge reply generation
    builder.add_node("write_hooks_and_reply", write_hooks_and_reply)

    # Edges
    builder.add_edge(START, "parse_intent_and_filters")

    # Fan-out
    builder.add_edge("parse_intent_and_filters", "fetch_watchlist")
    builder.add_edge("parse_intent_and_filters", "fetch_omdb_wildcards")
    builder.add_edge("parse_intent_and_filters", "fetch_web_candidates")

    # Fan-in
    builder.add_edge(
        ["fetch_watchlist", "fetch_omdb_wildcards", "fetch_web_candidates"],
        "rank_and_shortlist",
    )

    builder.add_edge("rank_and_shortlist", "verify_and_score")
    builder.add_conditional_edges(
        "verify_and_score",
        route_after_verification,
        {
            "rank_and_shortlist": "rank_and_shortlist",
            "write_hooks_and_reply": "write_hooks_and_reply",
        },
    )
    builder.add_edge("write_hooks_and_reply", END)

    memory = MemorySaver()
    return builder.compile(checkpointer=memory)


watch_graph = build_watch_graph()
