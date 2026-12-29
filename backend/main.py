from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"

load_dotenv(PROJECT_ROOT / ".env")
load_dotenv()

from backend.graph import watch_graph  # noqa: E402
from backend.tools import (  # noqa: E402
    add_title_to_watchlist,
    load_watchlist_data,
    mark_title_unwatched,
    mark_title_watched,
)

app = FastAPI(
    title="Next Watch Tonight's Watch Concierge",
    version="1.0.0",
)

app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


# ---------------------------------------------------------------------------
# Request / Response Models
# ---------------------------------------------------------------------------

class ChatFilters(BaseModel):
    language: str | None = None
    max_mins: int | None = Field(default=None, ge=15, le=240)
    genre: str | None = None
    platform: str | None = None
    format: str | None = None  # "movie", "web series", "tv show", "tv"


class ChatRequest(BaseModel):
    thread_id: str = Field(..., min_length=1)
    message: str = Field(..., min_length=1)
    filters: ChatFilters | None = None


class ChatResponse(BaseModel):
    reply: str
    picks: list[dict[str, Any]]
    locked_titles: list[str]
    constraints: str
    max_mins: int
    language_preference: str | None = None


class WatchedRequest(BaseModel):
    title: str = Field(..., min_length=1)


class WatchlistAddRequest(BaseModel):
    title: str = Field(..., min_length=1)
    media_type: str | None = None
    language: str | None = None
    genre: str | None = None
    notes: str | None = None


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/")
async def serve_index() -> FileResponse:
    index_path = FRONTEND_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Frontend index.html not found.")
    return FileResponse(index_path)


@app.get("/watchlist")
async def serve_watchlist_page() -> FileResponse:
    page_path = FRONTEND_DIR / "watchlist.html"
    if not page_path.exists():
        raise HTTPException(status_code=404, detail="Frontend watchlist.html not found.")
    return FileResponse(page_path)


@app.get("/api/health")
async def health_check() -> dict[str, Any]:
    return {
        "status": "ok",
        "gemini_configured": bool(os.getenv("GOOGLE_API_KEY", "").strip()),
        "omdb_configured": bool(os.getenv("OMDB_API_KEY", "").strip()),
    }


@app.post("/api/chat", response_model=ChatResponse)
async def chat_endpoint(payload: ChatRequest) -> ChatResponse:
    thread_id = payload.thread_id.strip()
    message = payload.message.strip()
    if not thread_id or not message:
        raise HTTPException(status_code=400, detail="thread_id and message are required.")

    graph_input: dict[str, Any] = {"messages": [HumanMessage(content=message)]}
    if payload.filters is not None:
        f = payload.filters
        graph_input["strict_filters"] = True
        if f.max_mins is not None:
            graph_input["max_mins"] = int(f.max_mins)
        graph_input["language_preference"] = (f.language or "").strip() or None
        graph_input["genre_hint"] = (f.genre or "").strip() or None
        graph_input["platform_preference"] = (f.platform or "").strip() or None
        fmt_raw = (f.format or "").strip().lower()
        if fmt_raw == "movie":
            graph_input["media_type_preference"] = "movie"
        elif fmt_raw in ("tv", "series", "web series", "tv show"):
            graph_input["media_type_preference"] = "tv"
        else:
            graph_input["media_type_preference"] = None

    try:
        result = await watch_graph.ainvoke(
            graph_input,
            config={"configurable": {"thread_id": thread_id}},
        )
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to generate watch recommendations: {exc}",
        ) from exc

    picks = list(result.get("verified_picks") or [])[:2]
    locked_picks = list(result.get("locked_picks") or [])
    locked_titles = [p.get("title", "") for p in locked_picks if p.get("title")]

    return ChatResponse(
        reply=result.get("assistant_reply") or "Here are two verified options for tonight.",
        picks=picks,
        locked_titles=locked_titles,
        constraints=result.get("cumulative_constraints") or message,
        max_mins=int(result.get("max_mins") or 120),
        language_preference=result.get("language_preference"),
    )


@app.post("/api/watched")
async def mark_watched_endpoint(payload: WatchedRequest) -> dict[str, Any]:
    try:
        return mark_title_watched(payload.title)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to mark watched: {exc}") from exc


@app.post("/api/unwatched")
async def mark_unwatched_endpoint(payload: WatchedRequest) -> dict[str, Any]:
    try:
        return mark_title_unwatched(payload.title)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to move back to watch: {exc}") from exc


@app.get("/api/watchlist")
async def get_watchlist_endpoint() -> dict[str, list[dict[str, Any]]]:
    try:
        return load_watchlist_data()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to load watchlist: {exc}") from exc


@app.post("/api/watchlist")
async def add_watchlist_endpoint(payload: WatchlistAddRequest) -> dict[str, Any]:
    try:
        return add_title_to_watchlist(
            title=payload.title,
            media_type=payload.media_type,
            language=payload.language,
            genre=payload.genre,
            notes=payload.notes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to update watchlist: {exc}") from exc
