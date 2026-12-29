# Next Watch

**Next Watch** is an AI-powered streaming watch assistant that eliminates decision fatigue by pitching **strictly 2 contrasting watch options** tailored to your mood, time limit, language, genre, format, and preferred platform.

Every suggestion combines your personal watchlist, **OMDb API** metadata/runtime verification, and **live web search** via **LangGraph** and **Google Gemini 2.5 Flash**, served through a fast, zero-build-step split-screen UI.

---

## Features

- **Strictly 2 Contrasting Picks:** Side-by-side Option A and Option B cards with posters, runtime, language, IMDb rating, and 2-sentence spoiler-free hooks.
- **Anti-Scroll Main Screen (`/`):** Fixed `100vh` split-screen layout with a conversational chat pane, quick-modifier chips (`+ Under 35m`, `+ Lighter/Comedy`, `+ Hindi Only`, `+ Swap Both`), and a structured filter panel (`Language`, `Duration`, `Genre`, `Platform`, `Format`).
- **Strict Filter Enforcement:** Filters applied from the panel are locked into graph state and enforced across watchlist filtering, OMDb discovery, verification, and reply generation.
- **Multi-Turn Refinement:** Use **`🔒 Keep This`** to lock a finalist, **`✕ Swap Out`** to reject one card and replace only that slot, or **`▶ Lock In & Mark Watched`** to move a title to your watched history.
- **Dedicated Watchlist Page (`/watchlist`):** Scrollable two-column view for **To Watch** and **Watched** with stats, progress bar, search/filter chips, add-title form, **Mark Watched**, and **↺ To Watch** actions.

---

## Tech Stack

- **Backend:** Python 3.12+, FastAPI, Uvicorn, Pydantic, `python-dotenv`, `httpx`
- **AI / Agent Orchestration:** LangGraph (`StateGraph` + `MemorySaver`), `langchain-google-genai` (`gemini-2.5-flash` with `.with_structured_output()`)
- **External Data Sources:**
  - **OMDb API** — movie, TV, and web series lookup, runtime, genre, language, poster, and IMDb rating
  - **DuckDuckGo HTML Search** — live web recommendations & Indian OTT context (no extra API key required)
- **Storage:** Local JSON (`backend/data/watchlist.json`)
- **Frontend:** Vanilla HTML5, CSS3, and JavaScript (no build step, served directly by FastAPI)

---

## Project Structure

```text
NextWatch/
├── backend/
│   ├── main.py          # FastAPI server, routes, static mounting
│   ├── state.py         # WatchState TypedDict definition
│   ├── tools.py         # OMDb API, web search, and watchlist JSON helpers
│   ├── nodes.py         # LangGraph nodes (intent, fan-out, ranking, verify, reply)
│   ├── graph.py         # Compiled StateGraph with MemorySaver checkpointer
│   └── data/
│       └── watchlist.json
├── frontend/
│   ├── index.html       # Split-screen home page (strictly 2 cards)
│   ├── watchlist.html   # Scrollable Watchlist & Watched page
│   ├── style.css        # Dark cinema UI styling
│   └── app.js           # Chat, filter panel, card actions, and modal logic
├── .env.example
├── .gitignore
├── requirements.txt
└── README.md
```

---

## Architecture

Next Watch uses a **parallel fan-out / fan-in** LangGraph workflow compiled with `MemorySaver()` (persisting conversation state per `thread_id`):

```mermaid
flowchart TD
    S((START)) --> P["1. parse_intent_and_filters<br/>Gemini + deterministic Keep/Swap<br/>Lock explicit strict filters"]

    P --> F1["2a. fetch_watchlist<br/>Filter watchlist.json"]
    P --> F2["2b. fetch_omdb_wildcards<br/>OMDb discovery pool"]
    P --> F3["2c. fetch_web_candidates<br/>DuckDuckGo web search"]

    F1 --> R["3. rank_and_shortlist<br/>Gemini merges all 3 pools<br/>Shortlists 4–6 contrasting titles"]
    F2 --> R
    F3 --> R

    R --> V["4. verify_and_score<br/>OMDb verify in parallel<br/>Enforce strict filters<br/>Pick top 2 contrasting winners"]

    V --> C{"verified < 2 AND<br/>retry_count < 2?"}
    C -- Yes --> R
    C -- No --> H["5. write_hooks_and_reply<br/>2-sentence spoiler-free hooks<br/>+ 1–2 sentence reply"]

    H --> E((END))
```

### API Endpoints

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/` | Serves the main split-screen home page |
| `GET` | `/watchlist` | Serves the dedicated Watchlist page |
| `GET` | `/api/health` | Checks `GOOGLE_API_KEY` and `OMDB_API_KEY` status |
| `POST` | `/api/chat` | Runs the LangGraph workflow for `{ thread_id, message, filters? }` |
| `GET` | `/api/watchlist` | Returns `to_watch` and `watched` arrays from `watchlist.json` |
| `POST` | `/api/watchlist` | Adds a new title to `to_watch` |
| `POST` | `/api/watched` | Moves a title from `to_watch` to `watched` |
| `POST` | `/api/unwatched` | Moves a title from `watched` back to `to_watch` |

---

## Setup Instructions

### 1. Prerequisites
- Python 3.10+ (3.12 recommended)
- A **Google Gemini API Key**
- A free **OMDb API Key** from https://www.omdbapi.com/apikey.aspx

### 2. Clone & Create Virtual Environment
```bash
git clone <your-repo-url>
cd NextWatch
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 3. Configure Environment Variables
```bash
cp .env.example .env
```
Edit `.env` and add your keys:
```env
GOOGLE_API_KEY=your_gemini_api_key_here
OMDB_API_KEY=your_omdb_api_key_here
```

### 4. Run the Server
```bash
uvicorn backend.main:app --reload
```

- **App:** http://127.0.0.1:8000
- **Watchlist:** http://127.0.0.1:8000/watchlist
- **Health Check:** http://127.0.0.1:8000/api/health
