# Yatra: an agentic AI travel planner

Describe a trip in plain words, like *"3 days in Jaipur from Ahmedabad for two, ₹40,000, we love forts and street food"*. Five AI agents then research, schedule and cost the trip for you. Every sight, restaurant and hotel in the plan is a real, named place from Wikipedia or OpenStreetMap. Every cost shows where its number came from.

Built with **Flask, LangGraph and Groq**, with plain HTML, CSS and JavaScript on the front end.

---

## Contents

- [Features](#features)
- [How it works](#how-it-works)
- [Tech stack](#tech-stack)
- [Getting started](#getting-started)
- [Configuration](#configuration)
- [Running the tests](#running-the-tests)
- [Project structure](#project-structure)
- [API](#api)
- [Data sources](#data-sources)
- [Limitations](#limitations)

---

## Features

- **Plan from a sentence or a form.** Yatra reads the origin, destination, dates, travellers, budget, interests, pace, stay level, diet and transport. It asks a short question when something important is missing or unclear.
- **Five cooperating agents**, orchestrated with LangGraph. A live progress screen shows what each agent is doing.
- **Real places only.** Sights come from Wikipedia's geographic search. Addresses and opening hours come from OpenStreetMap. Breakfast, lunch and dinner are named restaurants near where you'll be. Yatra never invents prices, ratings or availability.
- **Smart destination recognition.** Yatra understands:
  - former names: Bombay, Madras, Calcutta
  - nicknames: Pink City
  - airport codes: BLR, BOM
  - spelling mistakes: Banglore
  - regions: "somewhere in Himachal", "down south"

  When a name could mean more than one place (Bilaspur is in both Chhattisgarh and Himachal Pradesh), Yatra asks which one instead of guessing.
- **A budget you can read.** The plan shows a cost line for each category with its basis and a confidence level. If you're over budget, a budget-revision loop suggests priced ways to save.
- **A realistic schedule.**
  - Days are grouped by area, with road distances from OSRM.
  - Indoor sights move to rainy days, using the Open-Meteo forecast.
  - The schedule warns when it clashes with listed opening hours.
  - Long train and bus trips are scheduled as overnight journeys.
- **A map** with numbered sights, meals, stays and each day's route.
- **Edit in words.** You can say "make it cheaper", "add a day", "we're vegetarian" or "remove Hawa Mahal". Each change saves a new version, and you can compare any two versions.
- **A trip assistant** that answers questions about your trip and about specific places ("is there an A2B nearby?") using live searches.
- **Share and export.** You get a read-only share link (which you can turn off), a PDF and a copy-as-text option.
- **Works without an AI key.** Every agent has a rule-based fallback, so the whole app works offline from the LLM.

---

## How it works

```mermaid
flowchart LR
    U[Your request] --> P[Travel Planner]
    P -->|verified destination| R[Destination Researcher]
    R --> B1[Budget Analyst<br/>pre-check]
    B1 --> I[Itinerary Architect]
    I --> B2[Budget Analyst<br/>costing]
    B2 -->|over budget| I
    B2 --> RA[Recommendation Agent]
    RA --> Plan[Saved trip plan]
    P -.->|unclear| Q[Asks you a question]
```

| Agent | What it does | Data it uses |
|---|---|---|
| **Travel Planner** | Understands the request, verifies the origin and destination, splits the work into tasks, and asks when something is unclear. It also interprets change requests. | Groq LLM (with a rule-based fallback), the destination resolver |
| **Destination Researcher** | Finds attractions near the destination and drops places that are now hotels. It adds addresses, hours and the weather forecast, and finds places to stay and eat. | Wikipedia, OpenStreetMap, Open-Meteo |
| **Budget Analyst** | Checks which stay level and transport mode fit the budget before scheduling. It then costs the finished itinerary line by line and asks for revisions when the plan is over budget. | Catalogue hotel rates, Yatra's estimate rules |
| **Itinerary Architect** | Groups nearby sights into days, routes each day and puts real restaurants at each meal. It also checks opening hours and the weather. | Research results, OSRM routing |
| **Recommendation Agent** | Suggests extra sights, free alternatives, things to do nearby, similar destinations and tips, each with a reason. | Research results, OpenStreetMap, the catalogue |

### Destination recognition

Before any agent starts, `services/destination_resolver.py` turns what you typed into one verified place:

1. **Tidy the text.** It normalises case, accents and spaces, and splits off any state or country ("Aurangabad, Bihar").
2. **Check regions.** A state or area such as Kerala or "down south" lists the destinations inside it, and you pick one.
3. **Check verified names.** These are the 60-destination catalogue and [`data/destination_aliases.json`](yatra/data/destination_aliases.json): former names, local names, nicknames and airport codes.
4. **Fix spelling mistakes** by matching against the verified names.
5. **Search the map** (OpenStreetMap Nominatim) for any other place, with its state and country. Wikipedia search is the fallback.

Each result has a confidence level:

| Confidence | Example | What Yatra does |
|---|---|---|
| High | "BLR" → Bengaluru | Plans straight away |
| Medium | "Hamirpur" (most likely in Uttar Pradesh, but there's also one in Himachal Pradesh) | Asks you to confirm |
| Low | "Bilaspur" (Chhattisgarh or Himachal Pradesh) | Asks *"Which location did you mean?"* |

Every agent then works on that same verified place. Its id and coordinates are fixed for the whole run, so no agent looks the name up again. To teach Yatra a new name, add one line to the alias file; no code change is needed.

---

## Tech stack

| Layer | Technology |
|---|---|
| Backend | Python 3.11+, Flask 3 (app factory and blueprints), Pydantic 2 |
| Agents | LangGraph `StateGraph`, LangChain Core, Groq API (`openai/gpt-oss-120b`) with function calling |
| Front end | Jinja2 templates, plain CSS, vanilla JavaScript, Leaflet maps, Lucide icons |
| Storage | SQLite with versioned migrations |
| Background work | Persistent job runner (thread pool), progress sent with Server-Sent Events, with polling as a fallback |
| Export | ReportLab (PDF) |
| Testing | pytest with recorded API responses; Playwright for browser tests |
| Serving | Flask dev server, waitress (Windows) or gunicorn (Linux/macOS) |

---

## Getting started

You need **Python 3.11 or newer** and Git. Node.js is not needed.

### Windows (PowerShell)

```powershell
git clone https://github.com/<your-username>/yatra.git
cd yatra\yatra

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

copy env.example .env      # then add your Groq key to .env (optional)
python app.py
```

### macOS / Linux

```bash
git clone https://github.com/<your-username>/yatra.git
cd yatra/yatra

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp env.example .env        # then add your Groq key to .env (optional)
python app.py
```

Open **http://127.0.0.1:5000**. The database is created automatically in `yatra/instance/yatra.db`.

> If PowerShell blocks `Activate.ps1`, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.

---

## Configuration

All settings are optional and live in `yatra/.env` (copy it from [`env.example`](yatra/env.example)).

| Variable | Default | Purpose |
|---|---|---|
| `GROQ_API_KEY` | *(empty)* | Turns on the LLM features. Get a free key at [console.groq.com/keys](https://console.groq.com/keys). Without it, the agents use their rule-based versions. |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | Which Groq model to use |
| `DISABLE_LLM` | `0` | Set to `1` to force rule-based mode |
| `DATABASE_PATH` | `yatra/instance/yatra.db` | SQLite file |
| `HTTP_TIMEOUT_SECONDS` | `10` | Timeout for Wikipedia, OpenStreetMap and Open-Meteo requests |
| `FLASK_DEBUG` | `0` | Debug mode, for development only |
| `PORT` | `5000` | Port for `python app.py` |

> **Never commit `.env`.** It's listed in `.gitignore`. The API key is only read on the server; it never reaches the browser, the HTML or the logs.

---

## Running the tests

```powershell
cd yatra
python -m pytest -q --ignore=tests/e2e
```

There are **171 tests**, and they need no internet. Responses from Wikipedia, OpenStreetMap, Open-Meteo and OSRM were recorded once and are replayed from `tests/fixtures`. The tests cover:

- **The agents:** planning scenarios end to end (the Jaipur trip, a tight budget, vegetarian food, hostels, rain, a data source down, no API key), the budget revision loop, and edits and versions.
- **Destination recognition:** aliases, airport codes, nicknames, typos, places sharing a name, regions, several places in one request, state and country, unknown places, conflicting names, and that every agent receives the same verified place.
- **The trip assistant:** answers that stick to what its searches returned.
- **The app:** Flask pages, the API contract, input validation, background jobs and SSE, database migrations, and secret handling.

**Browser tests (optional)** run the whole journey in Chromium at desktop and phone sizes:

```powershell
pip install playwright
playwright install chromium
python -m pytest -q tests/e2e
```

---

## Project structure

```
yatra/                         repository root
├── README.md
├── .gitignore
└── yatra/                     the application
    ├── app.py                 Flask app factory; `python app.py` runs it
    ├── wsgi.py                entry point for waitress / gunicorn
    ├── config.py              settings from .env
    ├── requirements.txt
    ├── env.example            template for .env (no secrets)
    ├── agents/                the LangGraph workflow
    │   ├── orchestrator.py        graph, progress events, budget revision loop
    │   ├── travel_planner.py      understands the request, verifies places, asks questions
    │   ├── destination_researcher.py
    │   ├── budget_analyst.py
    │   ├── itinerary_architect.py
    │   ├── recommendation_agent.py
    │   ├── assistant.py           trip assistant (chat)
    │   ├── local_explorer.py      "how's this café?", "things to do nearby"
    │   ├── tools.py               tool registry for function calling
    │   └── parsing.py, common.py
    ├── services/
    │   ├── destination_resolver.py   aliases, typos, ambiguity, regions
    │   ├── wikipedia_service.py, osm_service.py, weather_service.py, routing_service.py
    │   ├── geo_service.py, budget_service.py, catalog_service.py, fx.py
    │   ├── llm_service.py, http_client.py
    │   └── trip_service.py, job_service.py, pdf_service.py
    ├── database/              SQLite access, Pydantic models, SQL migrations
    ├── routes/                blueprints: pages, trips, destinations, assistant, jobs
    ├── templates/             Jinja2 pages and components
    ├── static/                css/, js/, vendor/leaflet/, images/
    ├── data/
    │   ├── destinations.json          60 destinations with tags and hotel rates
    │   └── destination_aliases.json   other names, nicknames, airport codes, regions
    ├── utils/
    └── tests/                 pytest suites, recorded fixtures, e2e/ browser tests
```

---

## API

All endpoints use JSON. Errors look like `{"error": {"code": "...", "message": "..."}}` with a matching HTTP status. Planning and edits run as background jobs: the request returns **202** with a `jobId`, and progress is streamed over Server-Sent Events.

| Method | Path | What it does |
|---|---|---|
| POST | `/api/trips` | Start planning (202 job) |
| GET | `/api/jobs/<id>/events` | Live progress (SSE; resumes with `Last-Event-ID`) |
| GET | `/api/jobs/<id>?after=N` | The same events, by polling |
| POST | `/api/jobs/<id>/cancel` · `/retry` | Cancel, or retry a failed job |
| GET | `/api/trips` · `/api/trips/<id>?version=N` | Saved trips · one trip |
| DELETE | `/api/trips/<id>` | Delete a trip and its versions |
| POST | `/api/trips/<id>/versions` | Change the trip in words, creating a new version (202 job) |
| GET | `/api/trips/<id>/compare?from=1&to=2` | What changed between two versions |
| POST | `/api/trips/<id>/stops/remove` · `/stops/add` | Remove or add a stop |
| POST/DELETE | `/api/trips/<id>/share` | Create or turn off a read-only link |
| GET | `/trips/<id>/export.pdf` | PDF of the trip |
| GET | `/api/destinations` · `/suggest?q=` · `/<name>` | Catalogue · search suggestions with state and country · details |
| GET | `/api/weather?place=` | This week's forecast |
| POST | `/api/assistant` | Trip assistant (202 job) |
| GET | `/api/health` | LLM mode, schema version, data sources |

---

## Data sources

| Data | Source | Notes |
|---|---|---|
| Destination recognition | Yatra catalogue and alias list → OpenStreetMap Nominatim → Wikipedia | Live search only for places outside the catalogue |
| Sights, photos, descriptions | Wikipedia API | Live; photo details cached for 14 days |
| Addresses, opening hours, restaurants, hotels | OpenStreetMap (Nominatim, with Overpass as fallback) | Live; names and locations only, no prices or ratings |
| Road distances and routes | OSRM public server | Falls back to straight lines, clearly labelled |
| Weather | Open-Meteo | Up to 16 days ahead |
| Typical hotel rates | Hackathon organiser's catalogue data | Used for the accommodation estimate |
| Travel, food, transport, entry fees | Yatra's estimate rules | Always labelled as estimates, with a confidence level |

Map data © OpenStreetMap contributors. Photos and text are from Wikipedia under their own licences. Icons are [Lucide](https://lucide.dev) (ISC licence).

---

## Limitations

- **Costs are estimates.** OpenStreetMap has no prices, ratings or availability, so Yatra never shows them. Check prices before you book.
- **One base town per trip.** A request like "Mysore and Coorg" is recognised as two places, but Yatra plans them one at a time.
- **Coverage depends on OpenStreetMap.** Small towns may have few named restaurants or stays, and diet tags are often missing.
- **Free public services.** OSRM and Nominatim are shared public servers. When they're busy, Yatra falls back to estimates and labels them.
- **Weather** is available only up to 16 days ahead.
- **Background jobs** run inside the app process. Interrupted jobs can be retried after a restart, but they don't resume by themselves.
