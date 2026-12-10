"""The Flask app: pages, API contract, versions, edits, jobs and SSE, database, security."""
import json
import sqlite3
import time

import pytest
from conftest import BASE_REQUEST, stream

from database.db import Database, VersionExists

AGENTS = ["Travel Planner", "Destination Researcher", "Budget Analyst", "Itinerary Architect",
          "Recommendation Agent"]


def make_trip(client, **overrides):
    _steps, final = stream(client.post("/api/trips", json={**BASE_REQUEST, **overrides}))
    assert final["type"] == "result", final
    return final["plan"]


# ---- pages ----------------------------------------------------------------------------

def test_pages_render(client):
    plan = make_trip(client)
    for url in ["/", "/plan", "/trips", "/destinations", "/destinations/Jaipur", f"/trips/{plan['id']}",
                f"/trips/{plan['id']}?version=1"]:
        response = client.get(url)
        assert response.status_code == 200, url
        assert b"Yatra" in response.data and b"react" not in response.data.lower()
    home = client.get("/").get_data(as_text=True)
    assert "Your next adventure, planned intelligently." in home
    assert "Meet your five AI agents" in home and all(a in home for a in AGENTS)
    trip = client.get(f"/trips/{plan['id']}").get_data(as_text=True)
    for section in ('id="itinerary"', 'id="trip-map"', 'id="budget"', 'id="stay-eat"', 'id="versions"',
                    'id="assistant"', "Morning", "Afternoon", "Evening", "Emergency buffer"):
        assert section in trip, section


def test_missing_pages_are_404_html_and_api_errors_are_json(client):
    assert client.get("/trips/doesnotexist").status_code == 404
    assert b"doesn't exist" in client.get("/no-such-page").data or client.get("/no-such-page").status_code == 404
    response = client.get("/api/trips/doesnotexist")
    assert response.status_code == 404 and response.get_json()["error"]["code"] == "NOT_FOUND"
    assert client.get("/api/nothing-here").get_json()["error"]["code"] == "NOT_FOUND"


def test_static_assets_are_served(client):
    for path in ["/static/css/style.css", "/static/js/main.js", "/static/js/map.js",
                 "/static/vendor/leaflet/leaflet.js", "/static/images/icon.svg"]:
        assert client.get(path).status_code == 200, path


# ---- validation -------------------------------------------------------------------------

@pytest.mark.parametrize("payload, fragment", [
    ({}, "where you"),
    ({"destination": "Jaipur", "travellers": 0}, "travellers"),
    ({"destination": "Jaipur", "days": 30}, "days"),
    ({"destination": "Jaipur", "pace": "sprint"}, "pace"),
    ({"prompt": "x" * 1001}, "prompt"),
])
def test_trip_requests_are_validated(client, payload, fragment):
    response = client.post("/api/trips", json=payload)
    assert response.status_code == 422
    assert fragment in response.get_json()["error"]["message"]


def test_non_json_body_is_rejected(client):
    response = client.post("/api/trips", data="destination=Jaipur", content_type="application/x-www-form-urlencoded")
    assert response.status_code == 422 and response.get_json()["error"]["code"] == "VALIDATION"


def test_bad_query_arguments(client):
    plan = make_trip(client)
    assert client.get(f"/api/trips/{plan['id']}?version=abc").status_code == 422
    assert client.get(f"/api/trips/{plan['id']}?version=7").status_code == 404
    assert client.get(f"/api/trips/{plan['id']}/compare?from=1").status_code == 422
    assert client.get("/api/destinations/search").status_code == 422
    assert client.get("/api/weather").status_code == 422


# ---- versions and edits -------------------------------------------------------------------

def test_a_change_makes_a_new_version_and_keeps_the_old_one(app, client):
    plan = make_trip(client)
    database = app.extensions["yatra"]["db"]
    before = database.get_plan(plan["id"], 1)
    _s, final = stream(client.post(f"/api/trips/{plan['id']}/versions", json={"instruction": "make it more relaxed"}))
    assert final["version"] == 2 and final["plan"]["pace"] == "relaxed"
    assert database.get_plan(plan["id"], 1) == before  # version 1 untouched
    versions = client.get(f"/api/trips/{plan['id']}/versions").get_json()["versions"]
    assert [v["version"] for v in versions] == [1, 2] and versions[1]["instruction"] == "make it more relaxed"
    assert client.get(f"/api/trips/{plan['id']}").get_json()["version"] == 2
    assert client.get(f"/api/trips/{plan['id']}?version=1").get_json()["pace"] == "balanced"
    diff = client.get(f"/api/trips/{plan['id']}/compare?from=1&to=2").get_json()
    assert {"field": "Pace", "before": "balanced", "after": "relaxed"} in diff["fields"]
    assert diff["totalChange"] == diff["to"]["total"] - diff["from"]["total"]
    assert {row["key"] for row in diff["budget"]} >= {"stay", "food", "misc", "buffer"}


def test_saving_an_existing_version_number_is_refused(app, client):
    plan = make_trip(client)
    database = app.extensions["yatra"]["db"]
    stored = database.get_plan(plan["id"], 1)
    with pytest.raises(VersionExists):
        database.save_version(stored)


def test_remove_and_add_stops(client):
    plan = make_trip(client)
    first = next(i["title"] for d in plan["itinerary"] for i in d["items"] if i["kind"] == "visit")
    _s, removed = stream(client.post(f"/api/trips/{plan['id']}/stops/remove", json={"title": first}))
    titles = {i["title"] for d in removed["plan"]["itinerary"] for i in d["items"]}
    assert removed["version"] == 2 and first not in titles
    spare = client.get(f"/api/trips/{plan['id']}/recommendations").get_json()["unscheduled"]
    target = spare[0]["title"]
    _s, added = stream(client.post(f"/api/trips/{plan['id']}/stops/add", json={"title": target}))
    titles = {i["title"] for d in added["plan"]["itinerary"] for i in d["items"]}
    assert added["version"] == 3 and target in titles
    missing = client.post(f"/api/trips/{plan['id']}/stops/remove", json={"title": "Not A Real Place"})
    assert missing.status_code == 404


def test_accepting_an_over_budget_plan_keeps_the_version(client):
    plan = make_trip(client, budget=9000, style="luxury")
    assert plan["status"] == "needs_input"
    _s, accepted = stream(client.post(f"/api/trips/{plan['id']}/accept"))
    assert accepted["version"] == plan["version"] and accepted["plan"]["status"] == "ready"


def test_delete_removes_every_version_and_detail_row(app, client):
    plan = make_trip(client)
    stream(client.post(f"/api/trips/{plan['id']}/versions", json={"instruction": "make it cheaper"}))
    assert client.delete(f"/api/trips/{plan['id']}").status_code == 200
    with sqlite3.connect(app.config["DATABASE_PATH"]) as conn:
        for table in ("trip_versions", "itinerary_days", "itinerary_items", "budget_items", "accommodations",
                      "restaurants"):
            count = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE trip_id = ?", (plan["id"],)).fetchone()[0]
            assert count == 0, table
    assert client.delete(f"/api/trips/{plan['id']}").status_code == 404


# ---- agents report their real progress ------------------------------------------------------

def test_agent_events_follow_the_workflow(client):
    _s, final = stream(client.post("/api/trips", json=BASE_REQUEST))
    events = [(e["agent"], e["state"]) for e in final["agentEvents"]]
    assert events[0] == ("Travel Planner", "working") and events[-1] == ("Recommendation Agent", "completed")
    for agent in AGENTS:
        assert (agent, "working") in events and (agent, "completed") in events
    # Each agent finishes before the next one starts.
    working = [a for a, s in events if s == "working"]
    assert working == ["Travel Planner", "Destination Researcher", "Budget Analyst", "Itinerary Architect",
                       "Budget Analyst", "Recommendation Agent"]


def test_over_budget_shows_revising_and_needs_input(client):
    _s, final = stream(client.post("/api/trips", json={**BASE_REQUEST, "budget": 9000, "style": "luxury"}))
    states = [(e["agent"], e["state"]) for e in final["agentEvents"]]
    assert ("Itinerary Architect", "revising") in states
    assert ("Budget Analyst", "needs_input") in states


def test_a_vague_request_pauses_for_the_traveller(client):
    _s, final = stream(client.post("/api/trips", json={"prompt": "3 days in kerala for 2"}))
    assert final["needsInput"] and "tripId" not in final
    assert final["request"] == {"prompt": "3 days in kerala for 2"}  # so the page can resend with the answer
    assert ("Travel Planner", "needs_input") in [(e["agent"], e["state"]) for e in final["agentEvents"]]


def test_stored_agent_summary(client):
    plan = make_trip(client)
    agents = client.get(f"/api/trips/{plan['id']}/agents").get_json()["agents"]
    assert [a["agent"] for a in agents] == AGENTS
    assert all(a["state"] == "completed" and a["steps"] > 0 for a in agents)


# ---- background jobs and Server-Sent Events -----------------------------------------------

def test_jobs_really_run_in_the_background(tmp_path):
    """Regression: the worker thread has no Flask request, so services must not need one."""
    from app import create_app

    app = create_app({"TESTING": True, "DATABASE_PATH": str(tmp_path / "bg.db"), "LEGACY_DATABASE_PATH": None})
    client = app.test_client()
    started = client.post("/api/trips", json=BASE_REQUEST)
    assert started.status_code == 202
    job = started.get_json()
    status = {}
    for _ in range(200):
        status = client.get(job["statusUrl"]).get_json()
        if status["status"] not in ("queued", "running", "revising"):
            break
        time.sleep(0.05)
    assert status["status"] == "completed", status.get("error")
    assert client.get(f"/api/trips/{status['result']['tripId']}").status_code == 200


def _sse(response):
    events = []
    for block in response.get_data(as_text=True).split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line and not line.startswith(":"))
        if "data" in fields:
            events.append({"id": int(fields["id"]), "event": fields["event"], **json.loads(fields["data"])})
    return events


def test_sse_stream_and_resume(client):
    job = client.post("/api/trips", json=BASE_REQUEST).get_json()
    response = client.get(job["eventsUrl"])
    assert response.mimetype == "text/event-stream"
    events = _sse(response)
    assert [e["id"] for e in events] == list(range(1, len(events) + 1))
    assert events[-1]["event"] == "result" and {e["event"] for e in events} == {"status", "agent", "step", "result"}
    # A reconnecting browser sends Last-Event-ID and gets only what it missed.
    resumed = _sse(client.get(job["eventsUrl"], headers={"Last-Event-ID": str(len(events) - 3)}))
    assert [e["id"] for e in resumed] == [len(events) - 2, len(events) - 1, len(events)]
    polled = client.get(f"{job['statusUrl']}?after={len(events) - 1}").get_json()
    assert [e["id"] for e in polled["events"]] == [len(events)]


def test_unknown_job(client):
    assert client.get("/api/jobs/nope").status_code == 404
    assert client.get("/api/jobs/nope/events").status_code == 404
    assert client.get("/plan/progress/nope").status_code == 404


# ---- database -------------------------------------------------------------------------------

def test_schema_and_detail_tables(app, client):
    plan = make_trip(client)
    database = app.extensions["yatra"]["db"]
    assert database.schema_version() == 2
    assert database.count_rows("itinerary_days", plan["id"], 1) == plan["days"]
    visits = sum(len(d["items"]) for d in plan["itinerary"])
    assert database.count_rows("itinerary_items", plan["id"], 1) == visits
    assert database.count_rows("budget_items", plan["id"], 1) == len(plan["budget"]["categories"])
    with sqlite3.connect(app.config["DATABASE_PATH"]) as conn:
        assert conn.execute("PRAGMA foreign_key_list(trip_versions)").fetchall()


def test_migrations_run_once(tmp_path):
    path = str(tmp_path / "m.db")
    Database(path).set_favorite("Goa", True)
    reopened = Database(path)
    assert reopened.schema_version() == 2 and reopened.list_favorites() == ["Goa"]


def test_trips_from_the_previous_yatra_are_imported(tmp_path, app, client):
    plan = make_trip(client)
    stored = app.extensions["yatra"]["db"].get_plan(plan["id"])
    legacy = tmp_path / "old.db"
    with sqlite3.connect(legacy) as conn:
        conn.execute("CREATE TABLE plans (id TEXT PRIMARY KEY, body TEXT NOT NULL, updated_at TEXT)")
        conn.execute("INSERT INTO plans VALUES (?, ?, ?)", (stored["id"], json.dumps(stored), stored["updatedAt"]))
        conn.execute("CREATE TABLE favorites (name TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO favorites VALUES ('Udaipur')")
    database = Database(str(tmp_path / "new.db"), str(legacy))
    assert database.get_plan(stored["id"])["title"] == stored["title"]
    assert database.list_favorites() == ["Udaipur"]
    again = Database(str(tmp_path / "new.db"), str(legacy))  # the import runs only once
    assert len(again.list_versions(stored["id"])) == 1


# ---- destinations, weather, assistant -------------------------------------------------------

def test_destination_search_and_weather(client):
    found = client.get("/api/destinations/search?q=raj").get_json()["destinations"]
    assert {"Jaipur", "Udaipur"} <= {d["name"] for d in found}  # by state as well as name
    assert client.get("/api/destinations?interests=beaches").get_json()["destinations"][0]["name"]
    weather = client.get("/api/weather?place=Jaipur").get_json()
    assert weather["place"]["name"] == "Jaipur" and weather["weather"]["available"]


def test_assistant_history_is_saved(client):
    _s, first = stream(client.post("/api/assistant", json={"message": "hi"}))
    history = client.get(f"/api/assistant/{first['conversationId']}").get_json()["messages"]
    assert [m["role"] for m in history] == ["user", "assistant"]


# ---- security --------------------------------------------------------------------------------

def test_the_api_key_never_reaches_the_browser(monkeypatch, app, client, caplog):
    import dataclasses
    import sys

    import config

    secret = "gsk_test_secret_value_123"
    original = config.settings
    keyed = dataclasses.replace(original, groq_api_key=secret)
    for module in list(sys.modules.values()):
        if getattr(module, "settings", None) is original:
            monkeypatch.setattr(module, "settings", keyed)
    assert client.get("/api/health").get_json()["llm"]["enabled"] is True  # the key is really loaded
    seen = []
    for url in ["/", "/plan", "/destinations", "/trips", "/api/health", "/api/preferences", "/api/trips"]:
        response = client.get(url)
        seen.append(response.get_data(as_text=True))
        seen.append(str(dict(response.headers)))
    for path in ["main", "planner", "progress", "itinerary", "assistant", "map", "budget", "destinations", "trips"]:
        seen.append(client.get(f"/static/js/{path}.js").get_data(as_text=True))
    assert not any(secret in text for text in seen)
    assert secret not in caplog.text


def test_security_headers(client):
    response = client.get("/")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"


def test_untrusted_text_is_escaped_in_pages(client):
    plan = make_trip(client)
    stream(client.post(f"/api/trips/{plan['id']}/versions", json={"instruction": "<script>alert(1)</script> more food"}))
    page = client.get(f"/trips/{plan['id']}").get_data(as_text=True)
    assert "<script>alert(1)</script>" not in page


def test_user_agent_follows_wikimedia_and_osm_policy():
    """Wikipedia answers HTTP 403 to clients whose User-Agent has no contact URL or email."""
    from config import settings

    assert settings.user_agent.startswith("YatraTravelPlanner/") and "https://" in settings.user_agent
