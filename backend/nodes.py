from __future__ import annotations

import asyncio
import os
import re
from typing import Any, Literal

from dotenv import load_dotenv
from langchain_core.messages import AIMessage, HumanMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel, Field

from backend.state import WatchState
from backend.tools import (
    PROJECT_ROOT,
    _genre_matches,
    _language_matches,
    discover_omdb_wildcards,
    load_watchlist_data,
    normalize_language_code,
    search_and_verify_omdb,
    search_web_recommendations,
)

load_dotenv(PROJECT_ROOT / ".env")
load_dotenv()


# ---------------------------------------------------------------------------
# Structured Output Schemas
# ---------------------------------------------------------------------------

class IntentUpdate(BaseModel):
    cumulative_constraints: str = Field(
        description="Updated concise summary merging all active user preferences (mood, pacing, time, language, vibe)."
    )
    max_mins: int = Field(
        default=120,
        ge=15,
        le=240,
        description="Maximum runtime in minutes (movie runtime or single TV episode length).",
    )
    language_preference: str | None = Field(
        default=None,
        description="Two-letter ISO language code if user requires a specific language (e.g. 'hi', 'en', 'ta', 'te', 'ko'), else null.",
    )
    genre_hint: str | None = Field(
        default=None,
        description="Short genre/mood keyword for discovery (e.g. 'comedy', 'thriller', 'sci-fi', 'drama', 'crime'), else null.",
    )
    media_type_preference: Literal["movie", "tv"] | None = Field(
        default=None,
        description="Set to 'movie' if user strictly wants a movie, 'tv' for web series/TV show, else null.",
    )
    platform_preference: str | None = Field(
        default=None,
        description="Streaming platform name if user requested one (e.g. 'Netflix', 'Prime Video'), else null.",
    )
    keep_titles: list[str] = Field(
        default_factory=list,
        description="Exact titles from the currently shown picks that the user explicitly wants to keep/lock.",
    )
    reject_titles: list[str] = Field(
        default_factory=list,
        description="Exact titles from the currently shown picks that the user wants to swap out or reject.",
    )
    swap_all: bool = Field(
        default=False,
        description="True if the user asked to swap both / replace all current suggestions.",
    )


class CandidateChoice(BaseModel):
    title: str
    media_type: Literal["movie", "tv"] | None = None
    source: Literal["watchlist", "wildcard", "web"] = "wildcard"
    contrast_note: str = Field(
        default="",
        description="Short 3-6 word vibe label explaining why it contrasts with the other pick.",
    )


class DraftProposal(BaseModel):
    picks: list[CandidateChoice] = Field(
        default_factory=list,
        description="Ordered shortlist of 4-6 distinct, OMDb-searchable, contrasting watch candidates.",
    )


class HookItem(BaseModel):
    title: str
    hook: str = Field(
        description="Strictly 2 crisp, spoiler-free sentences tailored to the user's current mood and constraints."
    )


class HookBatch(BaseModel):
    items: list[HookItem] = Field(default_factory=list)


class ReplyOutput(BaseModel):
    reply: str = Field(
        description="Crisp 1-2 sentence conversational concierge response acknowledging the user's constraints and presenting the two contrasting picks."
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_llm(temperature: float = 0.2) -> ChatGoogleGenerativeAI:
    api_key = os.getenv("GOOGLE_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("Missing GOOGLE_API_KEY in environment/.env.")
    return ChatGoogleGenerativeAI(
        model="gemini-2.5-flash",
        temperature=temperature,
        google_api_key=api_key,
    )


def _norm(title: str | None) -> str:
    return (title or "").strip().strip('"').strip("'").lower()


def _extract_explicit_card_actions(
    user_text: str,
    shown_titles: list[str],
) -> tuple[list[str], list[str], bool]:
    """Deterministically detect Keep / Swap Out / Swap Both intents from UI button messages."""
    lower = user_text.lower()
    swap_all = any(
        phrase in lower
        for phrase in ("swap both", "replace both", "two fresh", "2 fresh", "new options")
    )

    keep_found: list[str] = []
    reject_found: list[str] = []

    for match in re.finditer(r'(?:keep|lock(?:\s+in)?)\s+["\']([^"\']+)["\']', user_text, re.IGNORECASE):
        keep_found.append(match.group(1).strip())
    for match in re.finditer(
        r'(?:swap(?:\s+out)?|replace|reject|remove|drop)\s+["\']([^"\']+)["\']',
        user_text,
        re.IGNORECASE,
    ):
        reject_found.append(match.group(1).strip())

    for title in shown_titles:
        t_esc = re.escape(title.strip())
        if not t_esc:
            continue
        if re.search(rf'\b(?:keep|lock(?:\s+in)?)\s+["\']?{t_esc}["\']?', user_text, re.IGNORECASE):
            keep_found.append(title)
        if re.search(
            rf'\b(?:swap(?:\s+out)?|replace|reject|remove|drop)\s+["\']?{t_esc}["\']?',
            user_text,
            re.IGNORECASE,
        ):
            reject_found.append(title)

    if keep_found and reject_found:
        swap_all = False

    return _dedupe_titles(keep_found), _dedupe_titles(reject_found), swap_all


def _latest_user_text(state: WatchState) -> str:
    for msg in reversed(state.get("messages", [])):
        if isinstance(msg, HumanMessage):
            return str(msg.content).strip()
        if isinstance(msg, dict) and msg.get("role") == "user":
            return str(msg.get("content", "")).strip()
    return ""


def _dedupe_titles(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for t in items:
        clean = t.strip()
        if clean and _norm(clean) not in seen:
            seen.add(_norm(clean))
            result.append(clean)
    return result


def _rating_float(item: dict[str, Any]) -> float:
    try:
        return float(item.get("imdb_rating") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _contrast_score(anchor: dict[str, Any], candidate: dict[str, Any]) -> float:
    """Higher score = stronger contrast with anchor + higher IMDb quality."""
    score = _rating_float(candidate)
    if candidate.get("source") != anchor.get("source"):
        score += 2.0
    if candidate.get("media_type") != anchor.get("media_type"):
        score += 1.5
    a_genres = {g.lower() for g in (anchor.get("genres") or [])}
    c_genres = {g.lower() for g in (candidate.get("genres") or [])}
    if a_genres and c_genres and not (a_genres & c_genres):
        score += 2.5
    elif a_genres and c_genres and len(a_genres & c_genres) < len(c_genres):
        score += 1.0
    return score


def _select_best_contrasting_pair(
    already_verified: list[dict[str, Any]],
    newly_verified: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Keep up to 2 picks maximizing contrast between Option A and Option B."""
    if len(already_verified) >= 2:
        return already_verified[:2]

    if len(already_verified) == 1:
        if not newly_verified:
            return already_verified
        anchor = already_verified[0]
        best_second = max(newly_verified, key=lambda c: _contrast_score(anchor, c))
        return [anchor, best_second]

    if len(newly_verified) <= 2:
        return newly_verified[:2]

    best_pair = (newly_verified[0], newly_verified[1])
    best_score = -1.0
    for i in range(len(newly_verified)):
        for j in range(i + 1, len(newly_verified)):
            a, b = newly_verified[i], newly_verified[j]
            pair_score = _contrast_score(a, b) + _rating_float(a) * 0.5
            if pair_score > best_score:
                best_score = pair_score
                best_pair = (a, b)
    return [best_pair[0], best_pair[1]]


def _filter_watchlist(
    watchlist: list[dict[str, Any]],
    rejected_norms: set[str],
    locked_norms: set[str],
    language_preference: str | None,
    media_type_preference: str | None = None,
    genre_hint: str | None = None,
    strict: bool = False,
) -> list[dict[str, Any]]:
    lang = normalize_language_code(language_preference)
    candidates: list[dict[str, Any]] = []
    for item in watchlist:
        title = (item.get("title") or "").strip()
        if not title:
            continue
        t_norm = _norm(title)
        if t_norm in rejected_norms or t_norm in locked_norms:
            continue
        item_lang = normalize_language_code(item.get("language"))
        if lang and item_lang and item_lang != lang:
            continue
        item_type = (item.get("media_type") or "").strip().lower()
        if media_type_preference and item_type and item_type != media_type_preference:
            continue
        if strict and genre_hint:
            item_genres = [g.strip() for g in (item.get("genre") or "").split(",") if g.strip()]
            if item_genres and not _genre_matches(item_genres, genre_hint):
                continue
        candidates.append({**item, "source": "watchlist"})
    return candidates


# ---------------------------------------------------------------------------
# Node 1: Intent & Filter Parsing
# ---------------------------------------------------------------------------

async def parse_intent_and_filters(state: WatchState) -> dict[str, Any]:
    """Merge the latest user turn into cumulative constraints, locks, rejections, and strict filters."""
    user_text = _latest_user_text(state)
    prev_constraints = state.get("cumulative_constraints") or ""
    prev_max_mins = int(state.get("max_mins") or 120)
    prev_lang = state.get("language_preference")
    prev_genre = state.get("genre_hint")
    prev_media_type = state.get("media_type_preference")
    prev_platform = state.get("platform_preference")
    strict_filters = bool(state.get("strict_filters"))
    prev_verified = list(state.get("verified_picks") or [])
    prev_locked = list(state.get("locked_picks") or [])
    rejected_titles = list(state.get("rejected_titles") or [])

    shown_titles = [p.get("title", "") for p in prev_verified if p.get("title")]
    locked_titles_prev = [p.get("title", "") for p in prev_locked if p.get("title")]

    intent: IntentUpdate | None = None
    try:
        llm = _get_llm(temperature=0.0).with_structured_output(IntentUpdate)
        system_prompt = (
            "You are the intent parser for 'Next Watch', a streaming watch concierge.\n"
            "Merge the user's latest message into their cumulative watch constraints.\n"
            "- Keep prior constraints unless the user explicitly overrides them.\n"
            "- If the user asks for something shorter (e.g. 'under 35m'), lower max_mins.\n"
            "- Map language names to 2-letter codes ('Hindi' -> 'hi', 'English' -> 'en', etc.).\n"
            "- Only put titles in keep_titles/reject_titles that match the currently shown picks.\n"
            "- Set swap_all=true if the user asks to swap both, replace both, or give 2 totally new options.\n"
            "Return structured output only."
        )
        human_prompt = (
            f"Previous constraints: {prev_constraints or 'None'}\n"
            f"Previous max_mins: {prev_max_mins}\n"
            f"Previous language_preference: {prev_lang}\n"
            f"Previous genre_hint: {prev_genre}\n"
            f"Currently shown picks: {shown_titles}\n"
            f"Currently locked picks: {locked_titles_prev}\n"
            f"Latest user message: {user_text}"
        )
        intent = await llm.ainvoke([("system", system_prompt), ("human", human_prompt)])
    except Exception:
        lower = user_text.lower()
        fallback_max = prev_max_mins
        if "35" in lower or "30" in lower:
            fallback_max = min(fallback_max, 35)
        elif "45" in lower:
            fallback_max = min(fallback_max, 45)
        elif "60" in lower or "hour" in lower:
            fallback_max = min(fallback_max, 60)

        fallback_lang = prev_lang
        if "hindi" in lower:
            fallback_lang = "hi"
        elif "english" in lower:
            fallback_lang = "en"

        fallback_genre = prev_genre
        for g in ("comedy", "thriller", "sci-fi", "crime", "drama", "action"):
            if g in lower:
                fallback_genre = g
                break

        keep_fb, reject_fb, swap_all_fb = _extract_explicit_card_actions(
            user_text, shown_titles
        )
        merged = f"{prev_constraints}; {user_text}".strip("; ") if prev_constraints else user_text
        intent = IntentUpdate(
            cumulative_constraints=merged,
            max_mins=fallback_max,
            language_preference=fallback_lang,
            genre_hint=fallback_genre,
            keep_titles=keep_fb,
            reject_titles=reject_fb,
            swap_all=swap_all_fb,
        )

    det_keep, det_reject, det_swap_all = _extract_explicit_card_actions(
        user_text, shown_titles
    )
    keep_norms = {_norm(t) for t in (list(intent.keep_titles) + det_keep)}
    reject_norms = {_norm(t) for t in (list(intent.reject_titles) + det_reject)}
    effective_swap_all = (intent.swap_all or det_swap_all) and not (keep_norms and reject_norms)

    for t in det_reject:
        rejected_titles.append(t)

    if effective_swap_all:
        for p in prev_verified:
            if p.get("title"):
                rejected_titles.append(p["title"])
        new_locked: list[dict[str, Any]] = []
        retained_verified: list[dict[str, Any]] = []
    else:
        for p in prev_verified:
            t_norm = _norm(p.get("title"))
            if t_norm in reject_norms:
                rejected_titles.append(p["title"])

        locked_map: dict[str, dict[str, Any]] = {}
        for p in prev_locked:
            t_norm = _norm(p.get("title"))
            if t_norm and t_norm not in reject_norms:
                locked_map[t_norm] = p
        for p in prev_verified:
            t_norm = _norm(p.get("title"))
            if t_norm in keep_norms and t_norm not in reject_norms:
                locked_map[t_norm] = p

        new_locked = list(locked_map.values())[:2]
        if keep_norms or reject_norms:
            retained_verified = list(new_locked)
        else:
            retained_verified = [
                p
                for p in new_locked
                if int(p.get("runtime_mins") or 0) <= (prev_max_mins if strict_filters else intent.max_mins) + (0 if strict_filters else 10)
            ]
            new_locked = list(retained_verified)

    rejected_titles = _dedupe_titles(rejected_titles)
    normalized_lang = normalize_language_code(
        prev_lang if strict_filters else intent.language_preference
    )
    effective_max_mins = prev_max_mins if strict_filters else intent.max_mins
    effective_genre = prev_genre if strict_filters else intent.genre_hint
    effective_media_type = (
        prev_media_type
        if strict_filters
        else (intent.media_type_preference or prev_media_type)
    )
    effective_platform = (
        prev_platform
        if strict_filters
        else (intent.platform_preference or prev_platform)
    )

    return {
        "cumulative_constraints": intent.cumulative_constraints,
        "max_mins": effective_max_mins,
        "language_preference": normalized_lang,
        "genre_hint": effective_genre,
        "media_type_preference": effective_media_type,
        "platform_preference": effective_platform,
        "strict_filters": strict_filters,
        "locked_picks": new_locked,
        "verified_picks": retained_verified,
        "draft_picks": [],
        "rejected_titles": rejected_titles,
        "watchlist_candidates": [],
        "omdb_pool": [],
        "web_results": [],
        "retry_count": 0,
    }


# ---------------------------------------------------------------------------
# Node 2a / 2b / 2c: Parallel Fan-Out Source Fetchers (disjoint state keys!)
# ---------------------------------------------------------------------------

async def fetch_watchlist(state: WatchState) -> dict[str, Any]:
    """Read and filter local watchlist.json strictly against active filters."""
    rejected_norms = {_norm(t) for t in state.get("rejected_titles") or []}
    locked_norms = {_norm(p.get("title")) for p in state.get("locked_picks") or []}
    data = load_watchlist_data()
    candidates = _filter_watchlist(
        data.get("to_watch", []),
        rejected_norms=rejected_norms,
        locked_norms=locked_norms,
        language_preference=state.get("language_preference"),
        media_type_preference=state.get("media_type_preference"),
        genre_hint=state.get("genre_hint"),
        strict=bool(state.get("strict_filters")),
    )
    return {"watchlist_candidates": candidates}


async def fetch_omdb_wildcards(state: WatchState) -> dict[str, Any]:
    """Query OMDb discovery pool once per turn."""
    if len(state.get("verified_picks") or []) >= 2:
        return {"omdb_pool": []}

    pool = await discover_omdb_wildcards(
        max_mins=int(state.get("max_mins") or 120),
        language_code=state.get("language_preference"),
        genre_hint=state.get("genre_hint"),
        media_type_filter=state.get("media_type_preference"),
        strict=bool(state.get("strict_filters")),
    )
    return {"omdb_pool": pool}


async def fetch_web_candidates(state: WatchState) -> dict[str, Any]:
    """Query live web search (DuckDuckGo HTML) once per turn."""
    if len(state.get("verified_picks") or []) >= 2:
        return {"web_results": []}

    results = await search_web_recommendations(
        max_mins=int(state.get("max_mins") or 120),
        language_code=state.get("language_preference"),
        genre_hint=state.get("genre_hint"),
        media_type_filter=state.get("media_type_preference"),
        platform_preference=state.get("platform_preference"),
    )
    return {"web_results": results}


# ---------------------------------------------------------------------------
# Node 3: Fan-In Rank & Shortlist (reused on retry without re-fetching pools)
# ---------------------------------------------------------------------------

async def rank_and_shortlist(state: WatchState) -> dict[str, Any]:
    """Merge Watchlist + OMDb + Web pools via Gemini to shortlist 4-6 contrasting titles."""
    verified = list(state.get("verified_picks") or [])
    open_slots = max(0, 2 - len(verified))
    if open_slots == 0:
        return {"draft_picks": []}

    max_mins = int(state.get("max_mins") or 120)
    lang = state.get("language_preference")
    genre_hint = state.get("genre_hint")
    media_type_pref = state.get("media_type_preference")
    platform_pref = state.get("platform_preference")
    constraints = state.get("cumulative_constraints") or "tonight's easy watch"
    retry_count = int(state.get("retry_count") or 0)

    rejected_norms = {_norm(t) for t in state.get("rejected_titles") or []}
    verified_norms = {_norm(p.get("title")) for p in verified}
    excluded_norms = rejected_norms | verified_norms

    wl_pool = [
        c
        for c in (state.get("watchlist_candidates") or [])
        if _norm(c.get("title")) not in excluded_norms
    ]
    wl_norms = {_norm(c.get("title")) for c in wl_pool}
    omdb_pool = [
        c
        for c in (state.get("omdb_pool") or [])
        if _norm(c.get("title")) not in excluded_norms and _norm(c.get("title")) not in wl_norms
    ]
    web_results = list(state.get("web_results") or [])

    target_drafts = max(4, open_slots + 4)
    draft_picks: list[dict[str, Any]] = []

    try:
        llm = _get_llm(temperature=0.35 + (0.2 * retry_count)).with_structured_output(DraftProposal)
        already_kept = [
            f"{p.get('title')} ({p.get('media_type')}, {p.get('source', 'watchlist')})"
            for p in verified
        ]
        wl_summary = [
            f"{c.get('title')} [{c.get('media_type') or 'auto'} | {c.get('language') or '?'} | {c.get('genre') or ''}]"
            for c in wl_pool[:10]
        ]
        omdb_summary = [
            f"{c.get('title')} [{c.get('media_type')} | {c.get('language') or '?'} | {c.get('release_year') or ''}]"
            for c in omdb_pool[:12]
        ]
        web_summary = [
            f"- {w['title']}: {w['snippet'][:220]}" for w in web_results[:6]
        ]

        retry_hint = (
            "\nNOTE: Previous shortlist failed strict verification. Propose DIFFERENT, well-known official titles that strictly match runtime/format/language/genre."
            if retry_count > 0
            else ""
        )
        system_prompt = (
            "You curate strictly 2 contrasting watch options for tonight.\n"
            f"Return an ordered shortlist of {target_drafts} REAL, IMDb/OMDb-searchable candidate titles "
            "by combining the watchlist pool, OMDb wildcard pool, web search snippets, and your film/TV knowledge.\n"
            "Rules:\n"
            "- STRICTLY obey max runtime, language, genre, format ('movie' vs 'tv'), and platform preferences.\n"
            "- Aim for strong contrast across tone, pacing, and source (watchlist vs wildcard/web).\n"
            "- Never repeat already kept or rejected titles.\n"
            "- Use exact, clean official titles (no years, brackets, or platform suffixes)."
            f"{retry_hint}"
        )
        human_prompt = (
            f"User constraints: {constraints}\n"
            f"Max runtime: {max_mins} mins | Language: {lang or 'any'} | Genre: {genre_hint or 'any'} | "
            f"Format: {media_type_pref or 'any'} | Platform: {platform_pref or 'any'}\n"
            f"Already kept slot(s): {already_kept}\n"
            f"Rejected/do-not-repeat titles: {list(state.get('rejected_titles') or [])}\n"
            f"Watchlist pool: {wl_summary}\n"
            f"OMDb Wildcard pool: {omdb_summary}\n"
            f"Web search snippets:\n" + ("\n".join(web_summary) if web_summary else "None returned")
        )
        proposal = await llm.ainvoke([("system", system_prompt), ("human", human_prompt)])

        seen_draft: set[str] = set()
        for pick in proposal.picks:
            t_norm = _norm(pick.title)
            if t_norm and t_norm not in excluded_norms and t_norm not in seen_draft:
                seen_draft.add(t_norm)
                draft_picks.append(
                    {
                        "title": pick.title.strip(),
                        "media_type": media_type_pref or pick.media_type,
                        "source": pick.source,
                        "contrast_note": pick.contrast_note.strip(),
                    }
                )
            if len(draft_picks) >= target_drafts:
                break
    except Exception:
        pass

    # Deterministic backfill from watchlist + OMDb pools
    seen_draft = {_norm(d.get("title")) for d in draft_picks}
    for c in wl_pool + omdb_pool:
        if len(draft_picks) >= target_drafts:
            break
        t_norm = _norm(c.get("title"))
        if t_norm and t_norm not in excluded_norms and t_norm not in seen_draft:
            draft_picks.append(
                {
                    "title": c["title"],
                    "media_type": media_type_pref or c.get("media_type"),
                    "source": c.get("source", "wildcard"),
                    "contrast_note": (
                        "From your watchlist" if c.get("source") == "watchlist" else "Fresh wildcard pick"
                    ),
                }
            )
            seen_draft.add(t_norm)

    return {"draft_picks": draft_picks}


# ---------------------------------------------------------------------------
# Node 4: Parallel OMDb Verify + Contrast Selection
# ---------------------------------------------------------------------------

async def verify_and_score(state: WatchState) -> dict[str, Any]:
    """Verify shortlisted titles on OMDb, strictly enforce filters, and pick top 2 contrasting winners."""
    verified = list(state.get("verified_picks") or [])
    draft_picks = list(state.get("draft_picks") or [])
    rejected_titles = list(state.get("rejected_titles") or [])
    max_mins = int(state.get("max_mins") or 120)
    lang_pref = state.get("language_preference")
    genre_pref = state.get("genre_hint")
    media_type_pref = state.get("media_type_preference")
    strict_filters = bool(state.get("strict_filters"))
    retry_count = int(state.get("retry_count") or 0)

    if not draft_picks:
        return {
            "verified_picks": verified[:2],
            "rejected_titles": _dedupe_titles(rejected_titles),
            "retry_count": retry_count + (1 if len(verified) < 2 else 0),
        }

    verified_norms = {_norm(p.get("title")) for p in verified}
    verified_ids = {p.get("imdb_id") or p.get("tmdb_id") for p in verified if p.get("imdb_id") or p.get("tmdb_id")}
    rejected_norms = {_norm(t) for t in rejected_titles}

    results = await asyncio.gather(
        *[
            search_and_verify_omdb(
                title=d.get("title", ""),
                media_type=media_type_pref or d.get("media_type"),
            )
            for d in draft_picks
        ]
    )

    runtime_cap = max_mins if strict_filters else max_mins + 10
    newly_verified: list[dict[str, Any]] = []
    for draft, info in zip(draft_picks, results):
        draft_title = draft.get("title", "")
        if not info.get("found"):
            rejected_titles.append(draft_title)
            rejected_norms.add(_norm(draft_title))
            continue

        runtime = int(info.get("runtime_mins") or 0)
        resolved_title = info.get("title") or draft_title
        resolved_norm = _norm(resolved_title)
        show_id = info.get("imdb_id") or info.get("tmdb_id")

        if resolved_norm in rejected_norms or _norm(draft_title) in rejected_norms:
            continue
        if resolved_norm in verified_norms or (show_id and show_id in verified_ids):
            continue

        fails_runtime = runtime > 0 and runtime > runtime_cap
        fails_type = bool(media_type_pref and info.get("media_type") != media_type_pref)
        fails_lang = bool(
            lang_pref
            and not _language_matches(
                info.get("raw_languages"), info.get("language") or "", lang_pref
            )
        )
        fails_genre = bool(
            strict_filters
            and genre_pref
            and not _genre_matches(info.get("genres") or [], genre_pref)
        )

        if fails_runtime or fails_type or fails_lang or fails_genre:
            rejected_titles.append(draft_title)
            rejected_norms.add(_norm(draft_title))
            if resolved_norm != _norm(draft_title):
                rejected_titles.append(resolved_title)
                rejected_norms.add(resolved_norm)
            continue

        enriched = {
            **info,
            "source": draft.get("source", "wildcard"),
            "contrast_note": draft.get("contrast_note", ""),
            "hook": "",
        }
        newly_verified.append(enriched)
        verified_norms.add(resolved_norm)
        if show_id:
            verified_ids.add(show_id)

    selected = _select_best_contrasting_pair(verified, newly_verified)
    next_retry = retry_count + (1 if len(selected) < 2 else 0)

    return {
        "verified_picks": selected,
        "draft_picks": [],
        "rejected_titles": _dedupe_titles(rejected_titles),
        "retry_count": next_retry,
    }


def route_after_verification(
    state: WatchState,
) -> Literal["rank_and_shortlist", "write_hooks_and_reply"]:
    """Retry re-ranking (without re-fetching pools) while < 2 picks verified and retries remain."""
    verified = state.get("verified_picks") or []
    retry_count = int(state.get("retry_count") or 0)
    if len(verified) < 2 and retry_count < 2:
        return "rank_and_shortlist"
    return "write_hooks_and_reply"


# ---------------------------------------------------------------------------
# Node 5: Hooks & Concierge Reply (runs ONCE at the end)
# ---------------------------------------------------------------------------

async def write_hooks_and_reply(state: WatchState) -> dict[str, Any]:
    """Generate 2-sentence spoiler-free hooks for the final picks and a crisp 1-2 sentence reply."""
    verified = list(state.get("verified_picks") or [])
    locked = list(state.get("locked_picks") or [])
    constraints = state.get("cumulative_constraints") or "tonight's mood"
    max_mins = int(state.get("max_mins") or 120)
    platform_pref = state.get("platform_preference")
    lang_pref = state.get("language_preference")
    genre_pref = state.get("genre_hint")
    media_type_pref = state.get("media_type_preference")
    user_text = _latest_user_text(state)

    # Generate hooks only for picks that don't already have one (e.g., locked picks)
    needs_hook = [p for p in verified if not (p.get("hook") or "").strip()]
    if needs_hook:
        hook_map: dict[str, str] = {}
        try:
            llm = _get_llm(temperature=0.45).with_structured_output(HookBatch)
            payload = [
                {
                    "title": p["title"],
                    "media_type": p.get("media_type"),
                    "runtime_mins": p.get("runtime_mins"),
                    "genres": p.get("genres", [])[:3],
                    "overview": (p.get("overview") or "")[:360],
                }
                for p in needs_hook
            ]
            system_prompt = (
                "Write a punchy, spoiler-free pitch hook for each title tailored to the user's mood.\n"
                "Rules:\n"
                "- Strictly 2 short sentences per title.\n"
                "- Zero plot spoilers, zero generic filler, no markdown."
            )
            human_prompt = f"User mood/constraints: {constraints}\nTitles: {payload}"
            batch = await llm.ainvoke([("system", system_prompt), ("human", human_prompt)])
            for item in batch.items:
                hook_map[_norm(item.title)] = item.hook
        except Exception:
            pass

        for p in needs_hook:
            overview = (p.get("overview") or "").strip()
            sentences = [
                s.strip()
                for s in overview.replace("!", ".").replace("?", ".").split(".")
                if s.strip()
            ]
            fallback = (
                ". ".join(sentences[:2]) + "."
                if sentences
                else f"Verified on OMDb ({', '.join(p.get('ott_platforms_in', ['IMDb'])[:1])}). A tight pick built for tonight's mood."
            )
            raw_hook = " ".join((hook_map.get(_norm(p["title"]), "") or "").strip().split())
            p["hook"] = raw_hook or fallback

    platform_note = (
        f" Note: OMDb doesn't verify live {platform_pref} availability, so double-check it's streaming there before pressing play."
        if platform_pref
        else ""
    )

    if len(verified) == 2:
        fallback_reply = (
            f"Locked in two contrasting OMDb-verified picks under {max_mins}m: "
            f"{verified[0]['title']} vs {verified[1]['title']}.{platform_note}"
        )
    elif len(verified) == 1:
        fallback_reply = (
            f"Only {verified[0]['title']} strictly matched all your active filters under {max_mins}m.{platform_note}"
        )
    else:
        fallback_reply = (
            f"No OMDb titles strictly matched all active filters "
            f"(lang={lang_pref or 'any'}, format={media_type_pref or 'any'}, genre={genre_pref or 'any'}, ≤{max_mins}m). "
            "Try loosening one filter and apply again."
        )

    reply_text = fallback_reply
    try:
        llm = _get_llm(temperature=0.4).with_structured_output(ReplyOutput)
        pick_titles = [
            f"{p['title']} ({p.get('runtime_mins')}m, {', '.join(p.get('ott_platforms_in', [])[:1])})"
            for p in verified
        ]
        locked_names = [p.get("title") for p in locked if p.get("title")]
        system_prompt = (
            "You are 'Next Watch', a sharp, friendly watch concierge.\n"
            "Write strictly 1-2 crisp sentences acknowledging the user's latest refinement and presenting the verified options.\n"
            "If a streaming platform was requested, briefly note that OMDb cannot confirm live platform availability.\n"
            "Do NOT list full synopses or bullet points—the cards on the right show all details."
        )
        human_prompt = (
            f"Latest message: {user_text}\n"
            f"Active constraints: {constraints}\n"
            f"Requested platform: {platform_pref or 'none'}\n"
            f"Locked picks: {locked_names}\n"
            f"Verified picks shown: {pick_titles}"
        )
        out = await llm.ainvoke([("system", system_prompt), ("human", human_prompt)])
        if out.reply and out.reply.strip():
            reply_text = out.reply.strip()
    except Exception:
        pass

    return {
        "verified_picks": verified[:2],
        "assistant_reply": reply_text,
        "messages": [AIMessage(content=reply_text)],
    }
