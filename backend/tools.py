from __future__ import annotations

import asyncio
import html
import json
import os
import re
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
DATA_FILE = BASE_DIR / "data" / "watchlist.json"
PROJECT_ROOT = BASE_DIR.parent

load_dotenv(PROJECT_ROOT / ".env")
load_dotenv()

OMDB_BASE_URL = "https://www.omdbapi.com/"

_RUNTIME_RE = re.compile(r"(\d+)")

LANGUAGE_CODE_TO_NAME: dict[str, str] = {
    "hi": "hindi",
    "en": "english",
    "ta": "tamil",
    "te": "telugu",
    "ml": "malayalam",
    "kn": "kannada",
    "ko": "korean",
    "ja": "japanese",
    "bn": "bengali",
    "mr": "marathi",
    "es": "spanish",
    "fr": "french",
    "de": "german",
}

LANGUAGE_NAME_TO_CODE: dict[str, str] = {v: k for k, v in LANGUAGE_CODE_TO_NAME.items()}


def _omdb_api_key() -> str:
    api_key = os.getenv("OMDB_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("Missing OMDB_API_KEY. Set OMDB_API_KEY in .env.")
    return api_key


def _parse_runtime(raw: str | None, media_type: str) -> int:
    if raw and raw != "N/A":
        match = _RUNTIME_RE.search(raw)
        if match:
            val = int(match.group(1))
            if val > 0:
                return val
    return 45 if media_type == "tv" else 110


def _clean_poster(raw: str | None) -> str | None:
    if not raw or raw.strip() in ("", "N/A"):
        return None
    return raw.strip()


def _clean_year(raw: str | None) -> str:
    if not raw or raw == "N/A":
        return ""
    return raw.strip()[:4]


def _omdb_type_param(media_type: str | None) -> str | None:
    if not media_type:
        return None
    val = media_type.lower().strip()
    if val in ("tv", "series"):
        return "series"
    if val == "movie":
        return "movie"
    return None


def _normalize_media_type(omdb_type: str | None) -> str:
    val = (omdb_type or "").lower().strip()
    return "tv" if val == "series" else "movie"


def normalize_language_code(lang: str | None) -> str | None:
    if not lang:
        return None
    val = lang.lower().strip()
    if val in LANGUAGE_NAME_TO_CODE:
        return LANGUAGE_NAME_TO_CODE[val]
    if val in LANGUAGE_CODE_TO_NAME:
        return val
    return val if len(val) == 2 else None


def _extract_primary_lang_code(raw_language: str | None) -> str:
    if not raw_language or raw_language == "N/A":
        return ""
    first = raw_language.split(",")[0].strip()
    return normalize_language_code(first) or first.lower()[:2]


def _format_rating_badge(data: dict[str, Any]) -> str:
    rating = (data.get("imdbRating") or "").strip()
    if rating and rating != "N/A":
        return f"IMDb {rating}/10"
    return "OMDb Verified"


def _genre_matches(record_genres: list[str], genre_hint: str | None) -> bool:
    if not genre_hint:
        return True
    hint = genre_hint.lower().strip()
    if hint in ("sci-fi", "scifi", "science fiction"):
        return any("sci" in g.lower() for g in record_genres)
    return any(hint in g.lower() or g.lower() in hint for g in record_genres)


def _language_matches(raw_languages: str | None, record_lang: str, target_lang: str | None) -> bool:
    if not target_lang:
        return True
    code = normalize_language_code(target_lang) or target_lang.lower().strip()
    lang_name = LANGUAGE_CODE_TO_NAME.get(code, code)
    raw = (raw_languages or "").lower()
    return code == (record_lang or "").lower() or lang_name in raw


def _to_structured_record(data: dict[str, Any], fallback_title: str = "") -> dict[str, Any]:
    media_type = _normalize_media_type(data.get("Type"))
    imdb_id = data.get("imdbID")
    rating_badge = _format_rating_badge(data)
    overview = (data.get("Plot") or "").strip()
    if overview == "N/A":
        overview = ""

    return {
        "found": True,
        "imdb_id": imdb_id,
        "tmdb_id": imdb_id,
        "title": (data.get("Title") or fallback_title).strip(),
        "media_type": media_type,
        "runtime_mins": _parse_runtime(data.get("Runtime"), media_type),
        "release_year": _clean_year(data.get("Year")),
        "language": _extract_primary_lang_code(data.get("Language")),
        "raw_languages": (data.get("Language") or "").strip(),
        "genres": [g.strip() for g in (data.get("Genre") or "").split(",") if g.strip() and g.strip() != "N/A"],
        "imdb_rating": data.get("imdbRating") if data.get("imdbRating") != "N/A" else None,
        "poster_url": _clean_poster(data.get("Poster")),
        "ott_platforms_in": [rating_badge],
        "overview": overview,
    }


async def search_and_verify_omdb(
    title: str,
    media_type: str | None = None,
) -> dict[str, Any]:
    """Lookup a movie or TV/web series on OMDb and return structured metadata."""
    empty_result: dict[str, Any] = {
        "found": False,
        "imdb_id": None,
        "tmdb_id": None,
        "title": title,
        "media_type": media_type or "movie",
        "runtime_mins": 0,
        "release_year": "",
        "language": "",
        "poster_url": None,
        "ott_platforms_in": [],
        "overview": "",
    }

    if not title or not title.strip():
        return empty_result

    try:
        api_key = _omdb_api_key()
    except RuntimeError as exc:
        return {**empty_result, "error": str(exc)}

    omdb_type = _omdb_type_param(media_type)

    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            params: dict[str, str] = {
                "apikey": api_key,
                "t": title.strip(),
                "plot": "short",
            }
            if omdb_type:
                params["type"] = omdb_type

            resp = await client.get(OMDB_BASE_URL, params=params)
            resp.raise_for_status()
            data = resp.json()

            if data.get("Response") == "True":
                return _to_structured_record(data, fallback_title=title)

            # Fallback to fuzzy search (s=) and fetch top match by IMDb ID (i=)
            search_params: dict[str, str] = {"apikey": api_key, "s": title.strip()}
            if omdb_type:
                search_params["type"] = omdb_type

            search_resp = await client.get(OMDB_BASE_URL, params=search_params)
            search_resp.raise_for_status()
            search_data = search_resp.json()
            items = search_data.get("Search") or []
            if not items:
                return empty_result

            top_id = items[0].get("imdbID")
            if not top_id:
                return empty_result

            detail_resp = await client.get(
                OMDB_BASE_URL,
                params={"apikey": api_key, "i": top_id, "plot": "short"},
            )
            detail_resp.raise_for_status()
            detail_data = detail_resp.json()
            if detail_data.get("Response") != "True":
                return empty_result

            return _to_structured_record(detail_data, fallback_title=title)
    except Exception as exc:
        return {**empty_result, "error": f"OMDb lookup failed: {exc}"}


async def discover_omdb_wildcards(
    max_mins: int = 120,
    language_code: str | None = None,
    genre_hint: str | None = None,
    media_type_filter: str | None = None,
    strict: bool = False,
) -> list[dict[str, Any]]:
    """Find wildcard movies & series via OMDb strictly matching active filters."""
    try:
        api_key = _omdb_api_key()
    except RuntimeError:
        return []

    safe_max_mins = max(15, int(max_mins or 120))
    target_lang = normalize_language_code(language_code)
    hint = (genre_hint or "").lower().strip()
    norm_type = _normalize_media_type(media_type_filter) if media_type_filter in ("movie", "tv", "series") else None

    if norm_type == "movie":
        search_types = ["movie"]
    elif norm_type == "tv":
        search_types = ["series"]
    else:
        search_types = ["movie", "series"]

    queries: list[str] = []
    if hint:
        queries.append(hint)
    if target_lang and target_lang in LANGUAGE_CODE_TO_NAME:
        queries.append(LANGUAGE_CODE_TO_NAME[target_lang])
    if not queries:
        queries = ["thriller", "comedy", "mystery"]
    elif len(queries) == 1:
        extra_by_genre = {
            "comedy": "funny",
            "thriller": "dark",
            "crime": "detective",
            "sci-fi": "space",
            "drama": "life",
            "action": "spy",
            "mystery": "secret",
            "romance": "love",
            "horror": "night",
            "documentary": "story",
        }
        if hint in extra_by_genre:
            queries.append(extra_by_genre[hint])

    raw_items: list[dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            tasks = [
                client.get(OMDB_BASE_URL, params={"apikey": api_key, "s": q, "type": s_type})
                for q in queries[:3]
                for s_type in search_types
            ]
            responses = await asyncio.gather(*tasks, return_exceptions=True)

            seen_ids: set[str] = set()
            for r in responses:
                if not isinstance(r, httpx.Response) or r.status_code != 200:
                    continue
                payload = r.json()
                for item in (payload.get("Search") or [])[:6]:
                    imdb_id = item.get("imdbID")
                    if imdb_id and imdb_id not in seen_ids:
                        seen_ids.add(imdb_id)
                        raw_items.append(item)

            # Enrich up to 12 candidates for strict multi-filter accuracy
            detail_tasks = [
                client.get(
                    OMDB_BASE_URL,
                    params={"apikey": api_key, "i": item["imdbID"], "plot": "short"},
                )
                for item in raw_items[:12]
            ]
            detail_resps = await asyncio.gather(*detail_tasks, return_exceptions=True)
    except Exception:
        return []

    scored: list[tuple[float, dict[str, Any]]] = []
    runtime_cap = safe_max_mins if strict else safe_max_mins + 10

    for r in detail_resps:
        if not isinstance(r, httpx.Response) or r.status_code != 200:
            continue
        data = r.json()
        if data.get("Response") != "True":
            continue

        record = _to_structured_record(data)

        if norm_type and record["media_type"] != norm_type:
            continue
        if record["runtime_mins"] > runtime_cap:
            continue
        if not _language_matches(record.get("raw_languages"), record["language"], target_lang):
            continue
        if not _genre_matches(record.get("genres") or [], genre_hint):
            continue

        rating_val = 0.0
        try:
            rating_val = float(record["imdb_rating"] or 0.0)
        except ValueError:
            rating_val = 0.0

        record["source"] = "wildcard"
        scored.append((rating_val, record))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in scored]


_DDG_LINK_RE = re.compile(
    r'<a[^>]*class="result__a"[^>]*>(.*?)</a>', re.IGNORECASE | re.DOTALL
)
_DDG_SNIPPET_RE = re.compile(
    r'<a[^>]*class="result__snippet"[^>]*>(.*?)</a>|<div[^>]*class="result__snippet"[^>]*>(.*?)</div>',
    re.IGNORECASE | re.DOTALL,
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _clean_html_text(raw: str) -> str:
    return " ".join(html.unescape(_HTML_TAG_RE.sub("", raw)).split()).strip()


async def search_web_recommendations(
    max_mins: int = 120,
    language_code: str | None = None,
    genre_hint: str | None = None,
    media_type_filter: str | None = None,
    platform_preference: str | None = None,
    max_results: int = 6,
) -> list[dict[str, str]]:
    """Run a lightweight web search (DuckDuckGo HTML) for watch recommendations & OTT context."""
    parts: list[str] = ["best"]
    if language_code:
        code = normalize_language_code(language_code) or language_code.lower().strip()
        parts.append(LANGUAGE_CODE_TO_NAME.get(code, code))
    if genre_hint:
        parts.append(genre_hint)
    if media_type_filter == "movie":
        parts.append("movies")
    elif media_type_filter == "tv":
        parts.append("web series tv shows")
    else:
        parts.append("movies web series")
    if max_mins and max_mins <= 60:
        parts.append(f"under {max_mins} minutes")
    if platform_preference:
        parts.append(f"on {platform_preference} India")
    else:
        parts.append("India OTT")

    query = " ".join(parts)

    try:
        async with httpx.AsyncClient(
            timeout=10.0,
            follow_redirects=True,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                )
            },
        ) as client:
            resp = await client.post(
                "https://html.duckduckgo.com/html/",
                data={"q": query},
            )
            if resp.status_code != 200:
                return []
            body = resp.text
    except Exception:
        return []

    titles = [_clean_html_text(m.group(1)) for m in _DDG_LINK_RE.finditer(body)]
    snippets = [
        _clean_html_text(m.group(1) or m.group(2) or "")
        for m in _DDG_SNIPPET_RE.finditer(body)
    ]

    results: list[dict[str, str]] = []
    for i, t in enumerate(titles[:max_results]):
        snip = snippets[i] if i < len(snippets) else ""
        if t or snip:
            results.append({"title": t, "snippet": snip, "query": query})
    return results


def load_watchlist_data() -> dict[str, list[dict[str, Any]]]:
    """Load local watchlist JSON data, creating default structure if missing."""
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    if not DATA_FILE.exists():
        default_data: dict[str, list[dict[str, Any]]] = {"to_watch": [], "watched": []}
        save_watchlist_data(default_data)
        return default_data

    with DATA_FILE.open("r", encoding="utf-8") as f:
        data = json.load(f)
    data.setdefault("to_watch", [])
    data.setdefault("watched", [])
    return data


def save_watchlist_data(data: dict[str, list[dict[str, Any]]]) -> None:
    """Persist watchlist JSON data cleanly."""
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    with DATA_FILE.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def mark_title_watched(title: str) -> dict[str, Any]:
    """Move a title from to_watch to watched (or record it in watched if external wildcard)."""
    data = load_watchlist_data()
    target = title.strip().lower()
    moved_item: dict[str, Any] | None = None
    remaining: list[dict[str, Any]] = []

    for item in data["to_watch"]:
        if (item.get("title") or "").strip().lower() == target:
            moved_item = item
        else:
            remaining.append(item)

    data["to_watch"] = remaining
    already_watched = any(
        (item.get("title") or "").strip().lower() == target for item in data["watched"]
    )

    if not already_watched:
        record = moved_item or {"title": title.strip(), "media_type": None, "language": ""}
        data["watched"].append(record)

    save_watchlist_data(data)
    return {"ok": True, "title": title.strip(), "moved_from_to_watch": moved_item is not None}


def mark_title_unwatched(title: str) -> dict[str, Any]:
    """Move a title from watched back to to_watch in watchlist.json."""
    data = load_watchlist_data()
    target = title.strip().lower()
    moved_item: dict[str, Any] | None = None
    remaining: list[dict[str, Any]] = []

    for item in data["watched"]:
        if (item.get("title") or "").strip().lower() == target:
            moved_item = item
        else:
            remaining.append(item)

    data["watched"] = remaining
    already_to_watch = any(
        (item.get("title") or "").strip().lower() == target for item in data["to_watch"]
    )

    if not already_to_watch:
        record = moved_item or {"title": title.strip(), "media_type": None, "language": ""}
        data["to_watch"].append(record)

    save_watchlist_data(data)
    return {"ok": True, "title": title.strip(), "moved_from_watched": moved_item is not None}


def add_title_to_watchlist(
    title: str,
    media_type: str | None = None,
    language: str | None = None,
    genre: str | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    """Add a new title to to_watch in watchlist.json if not already present."""
    clean_title = title.strip()
    if not clean_title:
        raise ValueError("Title cannot be empty.")

    data = load_watchlist_data()
    exists = any(
        (item.get("title") or "").strip().lower() == clean_title.lower()
        for item in data["to_watch"]
    )
    if exists:
        return {"ok": True, "added": False, "title": clean_title, "watchlist": data}

    entry: dict[str, Any] = {
        "title": clean_title,
        "media_type": (media_type or "").strip().lower() or None,
        "language": normalize_language_code(language) or (language or "").strip().lower(),
        "genre": (genre or "").strip(),
        "notes": (notes or "").strip(),
    }
    data["to_watch"].append(entry)
    save_watchlist_data(data)
    return {"ok": True, "added": True, "title": clean_title, "entry": entry, "watchlist": data}
