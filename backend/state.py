from __future__ import annotations

from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class WatchState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    cumulative_constraints: str
    max_mins: int
    language_preference: str | None
    genre_hint: str | None
    media_type_preference: str | None
    platform_preference: str | None
    strict_filters: bool
    # Parallel fan-out source pools (disjoint keys for parallel updates)
    watchlist_candidates: list[dict[str, Any]]
    omdb_pool: list[dict[str, Any]]
    web_results: list[dict[str, str]]
    # Selection, verification, and loop state
    locked_picks: list[dict[str, Any]]
    draft_picks: list[dict[str, Any]]
    verified_picks: list[dict[str, Any]]
    rejected_titles: list[str]
    retry_count: int
    assistant_reply: str
