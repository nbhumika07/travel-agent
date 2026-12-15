"""Storage, data-source failures, assistant chat, and the LLM tool-calling path."""
import json
import os
from types import SimpleNamespace

from conftest import BASE_REQUEST, stream

from config import settings
from database.db import Database
from services import llm_service as llm


def test_health_reports_modes(client):
    body = client.get("/api/health").get_json()
    assert body["status"] == "ok" and body["llm"]["enabled"] is False
    assert body["storage"]["mode"] == "sqlite" and body["storage"]["schemaVersion"] == 3


def test_unusable_database_path_falls_back_to_memory(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    database = Database(str(blocker / "sub" / "yatra.db"))  # parent is a file, cannot be created
    assert database.mode == "memory" and "could not be opened" in database.note
    database.set_favorite("Jaipur", True)
    assert database.list_favorites() == ["Jaipur"]


def test_sqlite_persists_across_restarts(app, client):
    _s, final = stream(client.post("/api/trips", json=BASE_REQUEST))
    reopened = Database(app.config["DATABASE_PATH"])  # a new process would do the same
    assert reopened.get_plan(final["tripId"])["title"] == final["plan"]["title"]
    assert reopened.get_preferences()["origin"] == "Ahmedabad"
    assert os.path.exists(app.config["DATABASE_PATH"])


def test_wikipedia_down_still_gives_a_plan_with_a_warning(client, replay):
    replay.fail.add("en.wikipedia.org")
    steps, final = stream(client.post("/api/trips", json=BASE_REQUEST))
    plan = final["plan"]
    assert any(s["status"] == "failed" and "search_attractions" in s["title"] for s in steps)
    assert any("couldn't load attraction descriptions" in w for w in plan["warnings"])
    # The plan still has real sights: the notable ones OpenStreetMap lists, marked with that source.
    visits = [i for d in plan["itinerary"] for i in d["items"] if i["kind"] == "visit"]
    assert visits and all(i["source"].startswith("OpenStreetMap") for i in visits)


def test_every_source_down_gives_free_days_and_says_so(client, replay):
    replay.fail.update({"en.wikipedia.org", "nominatim.openstreetmap.org", "overpass-api.de"})
    _s, final = stream(client.post("/api/trips", json=BASE_REQUEST))
    plan = final["plan"]
    assert all(i["kind"] != "visit" for d in plan["itinerary"] for i in d["items"])
    assert any("No visitable places" in w for w in plan["warnings"])
    assert any("couldn't retrieve nearby hotels and restaurants" in w for w in plan["warnings"])


def test_place_lookup_down_is_reported(client, replay):
    replay.fail.update({"geocoding-api.open-meteo.com", "en.wikipedia.org"})
    _s, final = stream(client.post("/api/trips", json={**BASE_REQUEST, "destination": "Lonavala", "origin": None}))
    assert final["type"] == "error" and final["code"] == "SOURCE_UNAVAILABLE"
    assert "isn't responding" in final["message"]


def test_assistant_answers_weather_question_with_a_tool(client):
    steps, final = stream(client.post("/api/assistant", json={"message": "Will it rain in Jaipur this week?"}))
    assert final["intent"] == "question" and "Light drizzle" in final["reply"]
    assert any(s["kind"] == "tool" and "get_weather_forecast" in s["title"] for s in steps)


def test_assistant_plans_and_then_modifies(client):
    _s, first = stream(client.post("/api/assistant", json={
        "message": "Plan a trip to Jaipur for 2 people from 10 Dec for 2 days"}))
    assert first["intent"] == "new_plan" and first["plan"]["days"] == 2
    conv, plan_id = first["conversationId"], first["plan"]["id"]
    _s, second = stream(client.post("/api/assistant", json={
        "message": "make it more relaxed", "conversationId": conv, "planId": plan_id}))
    assert second["intent"] == "modify_plan" and second["plan"]["version"] == 2
    _s, third = stream(client.post("/api/assistant", json={
        "message": "How much will this cost?", "conversationId": conv, "planId": plan_id}))
    assert third["intent"] == "question" and "estimated" in third["reply"]
    history = client.get(f"/api/assistant/{conv}").get_json()["messages"]
    assert [m["role"] for m in history] == ["user", "assistant"] * 3


def test_favorites_and_preferences(client):
    assert client.put("/api/favorites/Udaipur").get_json()["favorites"] == ["Udaipur"]
    assert client.get("/api/destinations").get_json()["destinations"][1]["favorite"] is True
    assert client.delete("/api/favorites/Udaipur").get_json()["favorites"] == []
    assert client.put("/api/preferences", json={"pace": "relaxed", "interests": ["food"]}).get_json()["pace"] == "relaxed"


def test_destination_cards_and_detail(client):
    cards = client.get("/api/destinations/cards", query_string={"names": "Jaipur,Udaipur,Panaji,Kyoto"}).get_json()["cards"]
    assert cards["Jaipur"]["image"].startswith("https://") and cards["Kyoto"] is None  # Kyoto not in fixtures
    detail = client.get("/api/destinations/Jaipur").get_json()
    assert detail["attractions"] and detail["weather"]["available"] and detail["similar"]
    assert client.get("/api/destinations/Nowhereville").status_code == 404


# ---- LLM path with a fake Groq client (no network) ------------------------------------

def _message(content=None, tool_calls=None):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=tool_calls))])


def _call(name, args, call_id="c1"):
    return SimpleNamespace(id=call_id, function=SimpleNamespace(name=name, arguments=json.dumps(args)))


class FakeGroq:
    """Scripted responses: the research agent picks tools, other calls get valid JSON."""

    def __init__(self, fail_json=False):
        self.fail_json = fail_json
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.calls.append(kw)
        if "tools" in kw:
            already = [m for m in kw["messages"] if m.get("role") == "tool"]
            if not already and "Destination Research" in kw["messages"][0]["content"]:
                return _message(tool_calls=[_call("search_attractions", {"destination": "Jaipur",
                                                                          "interests": ["heritage"]}),
                                            _call("get_weather_forecast", {"destination": "Jaipur",
                                                                           "start_date": "2026-12-10",
                                                                           "end_date": "2026-12-12"}, "c2")])
            return _message(content="Found attractions and the forecast.")
        if self.fail_json:
            raise TimeoutError("simulated timeout")
        system = kw["messages"][0]["content"]
        if "Extract the traveller" in system:
            return _message(json.dumps({"destination": "Jaipur", "days": 2, "travellers": 2}))
        if "day title" in system:
            return _message(json.dumps({"days": [{"day": 1, "title": "Pink City palaces", "note": "Start early."}]}))
        if "personalised" in system:
            return _message(json.dumps({"tips": [{"title": "Golden hour at Nahargarh", "detail": "Go late afternoon."}]}))
        if "summary" in system:
            return _message(json.dumps({"summary": "Two relaxed days among Jaipur's palaces and forts."}))
        return _message("{}")


def _with_llm(monkeypatch, fake):
    monkeypatch.setattr(settings.__class__, "llm_enabled", property(lambda self: True))
    monkeypatch.setattr(llm, "_get_client", lambda: fake)


def test_llm_research_agent_uses_function_calling(client, monkeypatch):
    fake = FakeGroq()
    _with_llm(monkeypatch, fake)
    steps, final = stream(client.post("/api/trips", json={"prompt": "2 days in Jaipur for 2 from 10 Dec",
                                                          "startDate": "2026-12-10"}))
    plan = final["plan"]
    llm_tools = [s for s in steps if s["kind"] == "tool" and s["data"]["chosenBy"] == "llm"]
    assert {s["data"]["tool"] for s in llm_tools} == {"search_attractions", "get_weather_forecast"}
    assert any(s["title"] == "Understood the request (LLM)" for s in steps)
    assert plan["itinerary"][0]["title"] == "Pink City palaces"
    assert plan["recommendations"][0]["title"] == "Golden hour at Nahargarh"
    assert plan["summary"].startswith("Two relaxed days") and plan["mode"]["llm"] is True


def test_llm_failures_fall_back_to_rules(client, monkeypatch):
    fake = FakeGroq(fail_json=True)
    _with_llm(monkeypatch, fake)
    steps, final = stream(client.post("/api/trips", json=BASE_REQUEST))
    assert final["plan"]["status"] == "ready"
    assert any(s["status"] == "fallback" and s["kind"] == "llm" for s in steps)


def test_region_destination_asks_which_place(client):
    steps, final = stream(client.post("/api/trips", json={"prompt": "3 days in kerala for 2"}))
    assert "Kerala covers several places" in final["needsInput"]["question"]
    assert {"Kochi", "Munnar"} <= {o["patch"]["destination"] for o in final["needsInput"]["options"]}


def test_assistant_rule_answers(client):
    def ask(message):
        _s, final = stream(client.post("/api/assistant", json={"message": message}))
        return final["reply"]

    assert ask("hi").startswith("Hi!")
    assert "whole region" in ask("what is famous in kerala") and "Munnar" in ask("what is famous in kerala")
    assert "Hawa Mahal" in ask("what is there to see in jaipur?")
    assert "AI model" in ask("what is the best time to visit jaipur") and "Forecast" not in ask("best time to visit jaipur")
    food = ask("where should we eat in jaipur?")
    assert "Marky Momos" in food and "Ganesh Restaurant" in food
    assert "prices" in food
    stay = ask("suggest a hostel to stay in jaipur, on a budget")
    assert "Joey's Hostel" in stay or "Horn Ok Please Hostel Jaipur" in stay
    assert "126 km" in ask("how far is mysore from bangalore")
    assert "couldn't find" in ask("tell me about Nowhereville")


def test_local_guide_finds_real_stays_and_food(app, client, replay):
    _s, final = stream(client.post("/api/trips", json={**BASE_REQUEST, "style": "budget", "budget": None}))
    plan = final["plan"]
    local = plan["local"]  # found by the Recommendation Agent inside the workflow
    stays = local["stays"]
    assert stays and stays[0]["fitsStyle"] and stays[0]["stay"] in ("hostel", "guest_house")
    assert {"Joey's Hostel", "Horn Ok Please Hostel Jaipur"} & {s["name"] for s in stays}
    assert not {"Girls hostel"} & {s["name"] for s in stays}  # unnamed/generic entries are skipped
    assert "prices" in local["note"] and local["source"].startswith("OpenStreetMap")
    eaten = [f["id"] for day in local["food"].values() for f in day]
    assert eaten and len(eaten) == len(set(eaten))  # no place repeated across days
    names = {f["name"] for day in local["food"].values() for f in day}
    assert {"Kailash Restaurant", "Marky Momos"} & names
    assert local["version"] == 1 and any("find_stays_and_food" in s["title"] for s in plan["agentTrace"])
    # Saved with the version: reading it again does not contact OpenStreetMap.
    calls = len(replay.calls)
    again = client.get(f"/api/trips/{plan['id']}").get_json()
    assert again["local"]["fetchedAt"] == local["fetchedAt"] and len(replay.calls) == calls
    # ...and in their own tables.
    database = app.extensions["yatra"]["db"]
    assert database.count_rows("accommodations", plan["id"], 1) == len(stays)
    assert database.count_rows("restaurants", plan["id"], 1) == len(eaten)


def test_local_guide_falls_back_to_overpass(client, replay):
    replay.fail.add("nominatim.openstreetmap.org")
    _s, final = stream(client.post("/api/trips", json=BASE_REQUEST))
    assert final["plan"]["local"]["stays"]
    assert any("overpass-api.de" in c for c in replay.calls)


def test_local_guide_failure_still_gives_a_plan_and_can_be_retried(client, replay):
    replay.fail.update({"overpass-api.de", "nominatim.openstreetmap.org"})
    steps, final = stream(client.post("/api/trips", json=BASE_REQUEST))
    plan = final["plan"]
    assert plan["status"] == "ready" and plan["local"] is None
    assert any(s["status"] == "failed" and "find_stays_and_food" in s["title"] for s in steps)
    _s, retry = stream(client.post(f"/api/trips/{plan['id']}/local"))
    assert retry["type"] == "error" and "Try again" in retry["message"]
    replay.fail.clear()
    _s, retry = stream(client.post(f"/api/trips/{plan['id']}/local"))
    assert retry["type"] == "result" and retry["local"]["stays"]
    saved = client.get(f"/api/trips/{plan['id']}").get_json()
    # A new version, with the restaurants now in the meals; version 1 stays as it was.
    assert saved["version"] == 2 and saved["local"]["stays"]
    assert any(i.get("venue") for d in saved["itinerary"] for i in d["items"] if i["kind"] == "meal")
    assert client.get(f"/api/trips/{plan['id']}?version=1").get_json()["local"] is None
