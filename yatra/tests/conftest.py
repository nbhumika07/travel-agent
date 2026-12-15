"""Test setup: replay real API responses (captured 2026-12-08, see fixtures/README.txt)
instead of using the network, fix "today", use a temporary SQLite file and no LLM."""
from __future__ import annotations

import json
import os
import sys
from datetime import date
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["DISABLE_LLM"] = "1"
os.environ["LEGACY_DATABASE_PATH"] = ""

FIXTURES = ROOT / "tests" / "fixtures"
TODAY = date(2026, 12, 8)
OSRM_RECORDED = "75.82687,26.92393;75.82450,26.92477;75.81653,26.94003"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class Replay:
    """Answers requests from fixtures. `fail` makes a host return HTTP 503."""

    def __init__(self):
        self.fail: set[str] = set()
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host, params = request.url.host, dict(request.url.params)
        self.calls.append(f"{host}{request.url.path}")
        if host in self.fail:
            return httpx.Response(503, text="unavailable")
        if host == "geocoding-api.open-meteo.com":
            name = params.get("name", "").lower()
            fixture = {"jaipur": "geocode_jaipur.json", "ahmedabad": "geocode_ahmedabad.json"}.get(
                name, "geocode_empty.json")
            return httpx.Response(200, json=load(fixture))
        if host == "api.open-meteo.com":
            data = load("forecast_jaipur.json")
            start, end = params["start_date"], params["end_date"]
            if start > "2026-12-23":
                return httpx.Response(400, json=load("forecast_out_of_range.json"))
            keep = [i for i, d in enumerate(data["daily"]["time"]) if start <= d <= end]
            data["daily"] = {k: [v[i] for i in keep] for k, v in data["daily"].items()}
            return httpx.Response(200, json=data)
        if host == "en.wikipedia.org":
            if params.get("generator") == "geosearch":
                return httpx.Response(200, json=load("wiki_geosearch_jaipur.json"))
            if params.get("generator") == "search":
                found = load("wiki_search.json").get(params.get("gsrsearch", "").strip().title())
                return httpx.Response(200, json=found or {"batchcomplete": True})
            if params.get("prop") == "description|extracts":
                intros = load("wiki_intros_jaipur.json")
                wanted = params.get("titles", "").split("|")
                pages = [p for p in intros["query"]["pages"] if p["title"] in wanted]
                missing = [{"ns": 0, "title": t, "missing": True} for t in wanted
                           if t not in {p["title"] for p in pages}]
                return httpx.Response(200, json={"batchcomplete": True, "query": {"pages": pages + missing}})
            data = load("wiki_pages_jaipur_udaipur_panaji.json")
            wanted = params.get("titles", "").split("|")
            pages = [p for p in data["query"]["pages"] if p["title"] in wanted]
            missing = [{"ns": 0, "title": t, "missing": True} for t in wanted
                       if t not in {p["title"] for p in pages}]
            return httpx.Response(200, json={"batchcomplete": True, "query": {"pages": pages + missing}})
        if host == "nominatim.openstreetmap.org":
            if params.get("layer") == "address":  # destination resolution (recorded 2026-12-10)
                return httpx.Response(200, json=load("nominatim_places.json").get(params.get("q", ""), []))
            if params.get("q") == "attraction":
                return httpx.Response(200, json=load("nominatim_jaipur_attractions.json"))
            searches = load("nominatim_jaipur_search.json")
            if params.get("q") in searches:
                return httpx.Response(200, json=searches[params["q"]])
            return httpx.Response(200, json=load("nominatim_jaipur.json").get(params.get("q", ""), []))
        if host == "router.project-osrm.org":
            # Only the recorded route exists; any other stops get OSRM's "no route" answer,
            # so plans in tests use the labelled straight-line fallback unless a test says otherwise.
            if request.url.path.endswith(OSRM_RECORDED):
                return httpx.Response(200, json=load("osrm_jaipur_3stops.json"))
            return httpx.Response(400, json={"code": "NoRoute", "message": "no recorded route"})
        if host == "overpass-api.de":
            return httpx.Response(200, json=load("overpass_jaipur.json"))
        return httpx.Response(404, text="no fixture")


@pytest.fixture(autouse=True)
def replay(monkeypatch):
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY",raising=False)
    monkeypatch.delenv("YATRA_OFFERS_FILE",raising=False)
    from services import geo_service, http_client, osm_service, routing_service, weather_service, wikipedia_service

    monkeypatch.setattr(osm_service, "NOMINATIM_GAP_SECONDS", 0)  # no need to pace recorded answers
    handler = Replay()
    http_client.use_transport(httpx.MockTransport(handler))
    monkeypatch.setattr(weather_service, "today", lambda: TODAY)
    geo_service._cache.clear()
    from services import destination_resolver
    destination_resolver._cache.clear()
    wikipedia_service._cache.clear()
    wikipedia_service._intro_cache.clear()
    routing_service.clear_cache()
    yield handler
    http_client.use_transport(None)


@pytest.fixture
def app(tmp_path):
    from app import create_app

    return create_app({
        "TESTING": True,
        "DATABASE_PATH": str(tmp_path / "yatra.db"),
        "LEGACY_DATABASE_PATH": None,
        "JOBS_SYNCHRONOUS": True,  # the job finishes before the 202 response is returned
    })


_current: dict = {}


@pytest.fixture
def client(app):
    _current["client"] = app.test_client()
    return _current["client"]


def stream(response) -> tuple[list[dict], dict]:
    """Follow a started job (202) to its end. Returns (trace steps, final event).
    A final result that names a trip also carries that saved version as `plan`."""
    assert response.status_code == 202, response.get_data(as_text=True)
    started = response.get_json()
    client = _current["client"]
    status = client.get(started["statusUrl"]).get_json()
    events = status["events"]
    steps = [e["step"] for e in events if e["type"] == "step"]
    final = dict(events[-1])
    assert final["type"] in ("result", "error")
    if final["type"] == "result" and final.get("tripId"):
        final["plan"] = client.get(f"/api/trips/{final['tripId']}?version={final['version']}").get_json()
    final["agentEvents"] = [e for e in events if e["type"] == "agent"]
    return steps, final


BASE_REQUEST = {"destination": "Jaipur", "origin": "Ahmedabad", "startDate": "2026-12-10",
                "endDate": "2026-12-12", "travellers": 2, "budget": 60000, "currency": "INR",
                "interests": ["heritage", "culture"], "pace": "balanced", "style": "mid"}
