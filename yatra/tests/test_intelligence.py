"""Does Yatra plan with real, sourced information? The ten scenarios from the functionality
audit, plus the features added with it (routing, sharing, PDF, jobs, image cache).

All external services answer from recorded responses (tests/fixtures), so these tests
check what the agents DO with real data, not what the internet says today."""
import json
import sqlite3
import time

import pytest
import conftest
from conftest import BASE_REQUEST, stream

from database.db import Database

JAIPUR_PROMPT = ("Plan a 3-day Jaipur trip from Ahmedabad for 2 people from 10 Dec. Our budget is ₹40,000. "
                 "We love forts, historical architecture, street food and cultural experiences.")


def plan_from(client, **request):
    steps, final = stream(client.post("/api/trips", json=request))
    assert final["type"] == "result", final
    return steps, final["plan"]


def items(plan, kind):
    return [i for d in plan["itinerary"] for i in d["items"] if i["kind"] == kind]


def research_of(app, plan):
    return app.extensions["yatra"]["db"].get_plan(plan["id"], plan["version"])["_research"]


# ---- 1. The Jaipur trip --------------------------------------------------------------------

def test_jaipur_trip_has_real_sourced_places(app, client):
    _s, plan = plan_from(client, prompt=JAIPUR_PROMPT)
    visits, meals = items(plan, "visit"), items(plan, "meal")
    names = {v["title"] for v in visits}
    # Named Jaipur attractions found by the research (not a fixed list), each with a reason and a source.
    assert {"Hawa Mahal", "Jantar Mantar, Jaipur", "Nahargarh Fort"} <= names
    for v in visits:
        assert v["lat"] and v["lon"] and v["description"] and v["why"]
        assert v["source"].endswith("(live)") and v["sourceUrl"].startswith("https://")
        assert v["costBasis"] and v["travelBasis"]
    assert any(v["address"] for v in visits)  # addresses from OpenStreetMap where it has them
    assert any(v["openingHours"] for v in visits)  # e.g. Hawa Mahal "Mon-Su 09:00-18:30"
    # Descriptions are real sentences from Wikipedia, not one-word labels.
    hawa = next(v for v in visits if v["title"] == "Hawa Mahal")
    assert hawa["description"].startswith("The Hawa Mahal is a palace in the city of Jaipur")
    # Every meal is at a named place from OpenStreetMap that exists in the research.
    food_ids = {f["id"] for f in research_of(app, plan)["food"]}
    assert meals and all(m["venue"] and m["venue"]["id"] in food_ids for m in meals)
    assert all(m["title"].split(" at ", 1)[1] == m["venue"]["name"] for m in meals)
    # Breakfast, lunch and dinner on a full day; the journey on the first and last days.
    middle = plan["itinerary"][1]["items"]
    assert [i["title"].split(" at ")[0] for i in middle if i["kind"] == "meal"] == ["Breakfast", "Lunch", "Dinner"]
    assert plan["itinerary"][0]["items"][0]["kind"] == "arrival"
    assert plan["itinerary"][-1]["items"][-1]["kind"] == "departure"
    # A real place to stay, and the budget broken down with its basis.
    assert plan["local"]["stays"] and all(s["reason"] for s in plan["local"]["stays"])
    keys = [c["key"] for c in plan["budget"]["categories"]]
    assert keys == ["travel", "return", "stay", "food", "local", "activities", "misc", "buffer"]
    assert all(c["basis"] and c["confidence"] and c["kind"] == "estimate" for c in plan["budget"]["categories"])
    assert plan["budget"]["perDay"] and plan["budget"]["utilisation"] <= 100
    assert plan["journey"]["mode"] in ("train", "flight") and plan["journey"]["km"] == 543


def test_places_that_are_now_hotels_are_not_sightseeing(client):
    _s, plan = plan_from(client, **BASE_REQUEST)
    names = {v["title"] for v in items(plan, "visit")}
    assert not names & {"Rambagh Palace, Jaipur", "Diggi Palace"}  # Wikipedia intros say "hotel"


def test_budget_is_the_sum_of_the_itinerary(client):
    _s, plan = plan_from(client, **BASE_REQUEST)
    budget = plan["budget"]
    assert sum(c["amount"] for c in budget["categories"]) == pytest.approx(budget["total"], abs=2)
    fees = next(c for c in budget["categories"] if c["key"] == "activities")["amount"]
    assert fees == pytest.approx(sum(v["cost"] for v in items(plan, "visit")), abs=len(items(plan, "visit")) + 1)
    travel = next(c for c in budget["categories"] if c["key"] == "travel")
    assert travel["mode"] == plan["journey"]["mode"]  # the budget prices the journey the schedule uses


# ---- 2. Budget constraints -------------------------------------------------------------------

def test_tight_budget_is_detected_revised_and_reported(client):
    steps, plan = plan_from(client, **{**BASE_REQUEST, "budget": 12000, "style": "luxury"})
    titles = [s["title"] for s in steps]
    assert any(t.startswith("Over budget by") for t in titles)
    revisions = [t for t in titles if t.startswith("Revision ")]
    assert revisions, titles
    # The itinerary was rebuilt (the Itinerary Architect ran again) and the budget recalculated.
    assert sum(1 for s in steps if s["agent"] == "Itinerary Architect" and s["kind"] == "agent") >= 2
    assert sum(1 for s in steps if s["agent"] == "Budget Analyst" and s["title"].startswith(("Over budget", "Itinerary fits"))) >= 2
    budget = plan["budget"]
    assert budget["withinBudget"] == (budget["total"] <= 12000)
    if not budget["withinBudget"]:
        assert plan["status"] == "needs_input" and plan["budget"]["savings"] is not None


def test_pre_check_prefers_cheaper_travel_over_cheaper_stays(client):
    steps, plan = plan_from(client, prompt=JAIPUR_PROMPT)
    # ₹40,000 doesn't fit mid-range stays with flights, but does with the train: keep mid stays.
    assert plan["style"] == "mid" and plan["journey"]["mode"] == "train"
    assert any("chose train travel to keep mid stays" in s["title"] for s in steps)


# ---- 3. Natural-language editing ---------------------------------------------------------------

def test_remove_hawa_mahal_and_add_another_historical_place(app, client):
    _s, v1 = plan_from(client, **BASE_REQUEST)
    before = {v["title"] for v in items(v1, "visit")}
    assert "Hawa Mahal" in before
    _s, final = stream(client.post(f"/api/trips/{v1['id']}/versions",
                                   json={"instruction": "Remove Hawa Mahal and add another historical attraction"}))
    v2 = final["plan"]
    after = {v["title"] for v in items(v2, "visit")}
    assert v2["version"] == 2 and "Hawa Mahal" not in after
    added = after - before
    assert added, "a new place should take the free slot"
    heritage = {"fort", "palace", "landmark", "religious", "museum"}
    assert any(v["category"] in heritage for v in items(v2, "visit") if v["title"] in added)
    assert "heritage" in v2["interests"]
    # Version 1 is untouched.
    assert "Hawa Mahal" in {v["title"] for v in items(client.get(f"/api/trips/{v1['id']}?version=1").get_json(), "visit")}


@pytest.mark.parametrize("instruction, check", [
    ("reduce transportation costs", lambda old, new: new["journey"]["mode"] != old["journey"]["mode"]
     and new["budget"]["total"] < old["budget"]["total"]),
    ("we only eat vegetarian food", lambda old, new: new["diet"] == "vegetarian"),
    ("stay in hostels", lambda old, new: new["style"] == "budget"),
    ("add one more day", lambda old, new: new["days"] == old["days"] + 1),
    ("make it more relaxed", lambda old, new: new["pace"] == "relaxed"),
    ("pack in more sightseeing", lambda old, new: new["pace"] == "packed"),
    ("add more food experiences", lambda old, new: "food" in new["interests"]),
])
def test_change_requests_modify_the_saved_trip(client, instruction, check):
    _s, old = plan_from(client, **BASE_REQUEST)
    _s, final = stream(client.post(f"/api/trips/{old['id']}/versions", json={"instruction": instruction}))
    new = final["plan"]
    assert new["version"] == old["version"] + 1 and check(old, new), instruction


# ---- 4. Restaurant discovery ---------------------------------------------------------------------

def test_vegetarian_restaurants_near_the_plan(client):
    _s, plan = plan_from(client, **BASE_REQUEST)
    _s, final = stream(client.post("/api/assistant", json={
        "message": "Find budget-friendly vegetarian restaurants near the planned attractions", "planId": plan["id"]}))
    reply = final["reply"]
    assert "within 1 km of the sights in your plan" in reply and "km from" in reply
    assert "Kabul Chicken Sajji" not in reply  # clearly not vegetarian
    assert "no prices" in reply.lower() and "₹" not in reply  # prices are not invented


def test_vegetarian_trip_meals_avoid_meat_places_and_say_when_unsure(client):
    _s, plan = plan_from(client, **{**BASE_REQUEST, "diet": "vegetarian"})
    meals = [m for m in items(plan, "meal") if m.get("venue")]
    assert meals and not any("chicken" in m["title"].lower() for m in meals)
    for m in meals:
        assert ("listed as serving vegetarian food" in m["why"]) or ("doesn't say whether" in m["why"])


# ---- 5. Accommodation discovery -------------------------------------------------------------------

def test_hostels_and_guest_houses_near_the_itinerary(client):
    _s, plan = plan_from(client, **BASE_REQUEST)
    _s, final = stream(client.post("/api/assistant", json={
        "message": "Find affordable hostels and guest houses near the itinerary", "planId": plan["id"]}))
    reply = final["reply"]
    assert "Hostel" in reply and "Girls hostel" not in reply  # generic map labels are skipped
    assert "Prices and availability aren't listed" in reply
    assert "no guest houses" in reply.lower()  # says what it could not find


# ---- 6. Weather -------------------------------------------------------------------------------------

def test_rainy_day_starts_indoors(client, monkeypatch):
    from services import weather_service

    real = weather_service.forecast

    def rainy(*args, **kwargs):
        result = real(*args, **kwargs)
        for day in result["days"]:
            if day["date"] == "2026-12-11":
                day.update(summary="Heavy rain", rainChance=90, wet=True)
        return result

    monkeypatch.setattr(weather_service, "forecast", rainy)
    _s, plan = plan_from(client, **BASE_REQUEST)
    day2 = plan["itinerary"][1]
    first_visit = next(i for i in day2["items"] if i["kind"] == "visit")
    assert first_visit["indoor"] and "indoors" in first_visit["why"]
    assert "Heavy rain expected" in day2["note"]


def test_no_forecast_outside_the_window_is_said_plainly(client):
    _s, plan = plan_from(client, **{**BASE_REQUEST, "startDate": "2027-01-20", "endDate": "2027-01-22"})
    assert plan["weather"]["available"] is False and plan["weather"]["reason"]
    assert all(d["weather"] is None for d in plan["itinerary"])
    page = client.get(f"/trips/{plan['id']}").get_data(as_text=True)
    assert "No forecast yet for this date" in page


# ---- 7. No API key -------------------------------------------------------------------------------------

def test_works_without_an_llm_key_and_says_so(client):
    steps, plan = plan_from(client, prompt=JAIPUR_PROMPT)
    assert plan["mode"]["llm"] is False and plan["status"] == "ready"
    assert any("Rule-based mode" in (s["detail"] or "") for s in steps)
    assert "rule-based agents (no AI key set)" in client.get(f"/trips/{plan['id']}").get_data(as_text=True)


# ---- 8. External API failure ----------------------------------------------------------------------

@pytest.mark.parametrize("down, warning", [
    ({"api.open-meteo.com"}, "couldn't get the weather forecast"),
    ({"nominatim.openstreetmap.org", "overpass-api.de"}, "couldn't retrieve nearby hotels and restaurants"),
])
def test_one_source_down_marks_the_gap_and_the_rest_works(client, replay, down, warning):
    replay.fail.update(down)
    _s, plan = plan_from(client, **BASE_REQUEST)
    assert any(warning in w for w in plan["warnings"])
    assert items(plan, "visit")  # sights still planned
    assert plan["budget"]["total"] > 0


# ---- 9. Persistence ----------------------------------------------------------------------------------

def test_trips_versions_and_jobs_survive_a_restart(tmp_path):
    from app import create_app

    config = {"TESTING": True, "DATABASE_PATH": str(tmp_path / "keep.db"), "LEGACY_DATABASE_PATH": None,
              "JOBS_SYNCHRONOUS": True}
    first = create_app(config).test_client()
    job = first.post("/api/trips", json=BASE_REQUEST).get_json()
    trip_id = first.get(job["statusUrl"]).get_json()["result"]["tripId"]
    first.post(f"/api/trips/{trip_id}/versions", json={"instruction": "make it more relaxed"})

    second = create_app(config).test_client()  # a new process on the same database
    versions = second.get(f"/api/trips/{trip_id}/versions").get_json()["versions"]
    assert [v["version"] for v in versions] == [1, 2]
    assert second.get(f"/api/trips/{trip_id}?version=1").get_json()["pace"] == "balanced"
    status = second.get(job["statusUrl"]).get_json()  # the finished job and its events are still there
    assert status["status"] == "completed" and status["events"][-1]["type"] == "result"


def test_interrupted_jobs_are_reported_and_can_be_retried(tmp_path):
    from app import create_app

    path = str(tmp_path / "crash.db")
    database = Database(path)
    database.create_job("abc123", "plan", None, {"action": "plan", "request": BASE_REQUEST})
    database.update_job("abc123", status="running")  # the server stopped while this was running

    client = create_app({"TESTING": True, "DATABASE_PATH": path, "LEGACY_DATABASE_PATH": None,
                         "JOBS_SYNCHRONOUS": True}).test_client()
    conftest._current["client"] = client
    status = client.get("/api/jobs/abc123").get_json()
    assert status["status"] == "failed" and status["events"][-1]["code"] == "INTERRUPTED"
    _s, final = stream(client.post("/api/jobs/abc123/retry"))
    assert final["type"] == "result" and final["plan"]["destination"]["name"] == "Jaipur"


def test_a_queued_job_can_be_cancelled(app):
    from services.job_service import JobRunner

    runner = JobRunner(app.extensions["yatra"]["db"], max_workers=1)
    started = []

    def slow(trace):
        started.append(1)
        time.sleep(0.5)
        return {"ok": True}

    first = runner.start("plan", slow)
    second = runner.start("plan", slow)  # waits: only one worker
    assert second.status == "queued"
    runner.cancel(second.id)
    assert second.status == "cancelled" and second.events[-1]["code"] == "CANCELLED"
    for _ in range(40):
        if first.status == "completed":
            break
        time.sleep(0.05)
    assert first.status == "completed" and len(started) == 1


def test_a_running_job_stops_at_the_next_agent(app, client, monkeypatch):
    from services import job_service

    jobs = app.extensions["yatra"]["jobs"]
    original = jobs.start

    def start_and_cancel(kind, work, **kwargs):
        def cancelling(trace):
            jobs._jobs[next(reversed(jobs._jobs))].cancel_requested = True  # traveller pressed Cancel
            return work(trace)
        return original(kind, cancelling, **kwargs)

    monkeypatch.setattr(jobs, "start", start_and_cancel)
    _s, final = stream(client.post("/api/trips", json=BASE_REQUEST))
    assert final["type"] == "error" and final["code"] == "CANCELLED"
    assert client.get("/api/trips").get_json()["trips"] == []  # nothing saved
    assert job_service.JobCancelled


# ---- 10. Real agent execution ---------------------------------------------------------------------------

def test_the_final_plan_is_derived_from_what_the_agents_did(app, client):
    steps, plan = plan_from(client, **BASE_REQUEST)
    research = research_of(app, plan)
    by_agent = {}
    for s in steps:
        by_agent.setdefault(s["agent"], []).append(s)
    tools = {(s["agent"], (s.get("data") or {}).get("tool")) for s in steps if s["kind"] == "tool"}
    assert ("Travel Planner", "get_destination_info") in tools
    assert {("Destination Researcher", t) for t in ("search_attractions", "get_attraction_intros",
                                                     "find_attraction_details", "find_stays_and_food")} <= tools
    assert ("Budget Analyst", "estimate_trip_cost") in tools
    assert ("Itinerary Architect", "route_day") in tools
    assert ("Recommendation Agent", "recommend_destinations") in tools
    # Everything in the plan comes from the research: sights, meals, the stay.
    attraction_ids = {a["id"] for a in research["attractions"]}
    assert all(v["placeId"] in attraction_ids for v in items(plan, "visit"))
    stay_ids = {s["id"] for s in research["stays"]}
    check_in = next(i for i in items(plan, "free") if i["title"].startswith("Check in at"))
    assert check_in["venue"]["id"] in stay_ids
    assert {s["id"] for s in plan["local"]["stays"]} <= stay_ids


# ---- Routing, sharing, PDF, images ------------------------------------------------------------------------

def test_osrm_road_route_is_parsed():
    from services import routing_service

    route = routing_service.route([(26.9239320, 75.8268652), (26.9247694, 75.8245002), (26.9400336, 75.8165299)])
    assert [leg["km"] for leg in route["legs"]] == [0.7, 14.7]  # Nahargarh is up a hill road
    assert route["geometry"][0] == [26.92389, 75.82707] and route["source"].startswith("OSRM")


def test_itinerary_uses_road_distances_when_routing_answers(client, monkeypatch):
    from services import routing_service
    from utils.geo_math import distance_km

    def fake_route(points):
        legs = [{"km": round(distance_km(*a, *b) * 1.4, 1), "osrmMinutes": 1.0} for a, b in zip(points, points[1:])]
        return {"legs": legs, "geometry": [list(p) for p in points], "km": sum(leg["km"] for leg in legs),
                "source": routing_service.SOURCE}

    monkeypatch.setattr(routing_service, "route", fake_route)
    _s, plan = plan_from(client, **BASE_REQUEST)
    visits = items(plan, "visit")
    assert all(v["travelBasis"] == "road distance (OSRM)" for v in visits)
    assert all(d["route"] and d["route"]["geometry"] for d in plan["itinerary"] if any(
        i["kind"] == "visit" for i in d["items"]))


def test_routing_failure_falls_back_to_labelled_straight_lines(client):
    _s, plan = plan_from(client, **BASE_REQUEST)  # recorded OSRM has no route for these stops
    assert all(v["travelBasis"] == "straight line (approximate)" for v in items(plan, "visit"))
    assert all(d["route"] is None for d in plan["itinerary"])


def test_sharing_is_read_only_and_can_be_turned_off(client):
    _s, plan = plan_from(client, **BASE_REQUEST)
    url = client.post(f"/api/trips/{plan['id']}/share").get_json()["url"]
    token = url.rsplit("/", 1)[1]
    assert len(token) >= 20
    page = client.get(f"/shared/{token}").get_data(as_text=True)
    assert plan["title"] in page and "read-only" in page
    for editing in ("change-form", "data-remove-stop", "delete-trip", 'id="assistant"', "compare-form"):
        assert editing not in page
    assert client.get(f"/shared/{token}/export.pdf").mimetype == "application/pdf"
    client.delete(f"/api/trips/{plan['id']}/share")
    assert client.get(f"/shared/{token}").status_code == 404


def test_pdf_export_contains_the_itinerary(client):
    _s, plan = plan_from(client, **BASE_REQUEST)
    response = client.get(f"/trips/{plan['id']}/export.pdf")
    assert response.mimetype == "application/pdf" and response.data.startswith(b"%PDF")
    assert "attachment" in response.headers["Content-Disposition"]
    assert len(response.data) > 5000


def test_destination_images_are_cached_and_sized(app, client, replay):
    first = client.get("/api/destinations/cards?names=Jaipur,Udaipur").get_json()["cards"]
    assert "/330px-" in first["Jaipur"]["imageSmall"] and "/1280px-" in first["Jaipur"]["imageLarge"]
    calls = len(replay.calls)
    again = client.get("/api/destinations/cards?names=Jaipur,Udaipur")
    assert len(replay.calls) == calls  # served from the SQLite cache
    assert again.headers["Cache-Control"].startswith("public")
    listed = {d["name"]: d for d in client.get("/api/destinations").get_json()["destinations"]}
    assert listed["Jaipur"]["image"] and "/330px-" in listed["Jaipur"]["image"]
    home = client.get("/").get_data(as_text=True)
    assert 'fetchpriority="high"' in home and 'loading="lazy"' in home


def test_static_files_are_versioned_for_long_caching(client):
    home = client.get("/").get_data(as_text=True)
    assert "/static/css/style.css?v=" in home
    response = client.get("/static/css/style.css")
    assert response.cache_control.max_age == 7 * 24 * 3600


def test_parsing_of_diet_and_transport():
    from datetime import date

    from agents.parsing import parse_request

    found = parse_request(JAIPUR_PROMPT + " Pure veg, by train please.", date(2026, 12, 8))
    assert found["diet"] == "vegetarian" and found["transport"] == "train"
    assert found["origin"] == "Ahmedabad" and found["destination"] == "Jaipur" and found["budget"] == 40000
    assert "diet" not in parse_request("3 days in Goa, non veg is fine", date(2026, 12, 8))
