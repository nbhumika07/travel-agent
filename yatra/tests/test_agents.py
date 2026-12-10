"""The multi-agent workflow end to end through the HTTP API (rule-based mode)."""
from conftest import BASE_REQUEST, stream


def make_plan(client, **overrides):
    steps, final = stream(client.post("/api/trips", json={**BASE_REQUEST, **overrides}))
    return steps, final


def test_full_workflow_runs_all_five_agents(client):
    steps, final = make_plan(client)
    assert final["type"] == "result", final
    plan = final["plan"]
    agents = {s["agent"] for s in steps}
    assert {"Orchestrator", "Travel Planner", "Destination Researcher", "Budget Analyst",
            "Itinerary Architect", "Recommendation Agent"} <= agents
    tools = [s["data"]["tool"] for s in steps if s["kind"] == "tool"]
    assert {"get_destination_info", "search_attractions", "get_weather_forecast", "estimate_trip_cost",
            "recommend_destinations"} <= set(tools)
    # Task decomposition is recorded with the plan.
    assert any(s["title"] == "Split the work into tasks" for s in steps)
    assert plan["mode"]["llm"] is False and plan["status"] == "ready"
    assert len(plan["itinerary"]) == 3 and plan["startDate"] == "2026-12-10"
    first, last = plan["itinerary"][0]["items"], plan["itinerary"][-1]["items"]
    assert first[0]["kind"] == "arrival" and "Ahmedabad" in first[0]["title"]
    assert last[-1]["kind"] == "departure"
    visits = [i for d in plan["itinerary"] for i in d["items"] if i["kind"] == "visit"]
    assert len(visits) >= 5 and len({v["placeId"] for v in visits}) == len(visits)
    assert all(v["lat"] and v["url"].startswith("https://en.wikipedia.org/wiki/") for v in visits)
    # The real forecast is attached to each day.
    assert plan["itinerary"][1]["weather"]["summary"] == "Light drizzle"
    budget = plan["budget"]
    assert budget["total"] == sum(c["amount"] for c in budget["categories"])
    assert budget["withinBudget"] is True and budget["limit"] == 60000
    assert {c["key"] for c in budget["categories"]} >= {"travel", "stay", "food", "local", "activities"}
    assert any(r["type"] == "place" for r in plan["recommendations"])
    assert any(r["type"] == "destination" for r in plan["recommendations"])
    assert plan["agentTrace"] and "_research" not in plan


def test_times_are_in_order_and_meals_are_placed(client):
    _steps, final = make_plan(client, origin=None, budget=None)
    for day in final["plan"]["itinerary"]:
        times = [i["time"] for i in day["items"]]
        assert times == sorted(times), times
        # Every evening meal is at a real, named place from OpenStreetMap, with a map link.
        dinner = next(i for i in day["items"] if i["kind"] == "meal" and i["title"].startswith("Dinner"))
        assert dinner["title"].startswith("Dinner at ") and dinner["venue"]["name"] in dinner["title"]
        assert dinner["source"] == "OpenStreetMap (live)" and dinner["sourceUrl"].startswith("https://www.openstreetmap.org/")


def test_plan_is_saved_and_listed(client):
    _s, final = make_plan(client)
    plan_id = final["plan"]["id"]
    assert client.get(f"/api/trips/{plan_id}").get_json()["id"] == plan_id
    assert [p["id"] for p in client.get("/api/trips").get_json()["trips"]] == [plan_id]
    assert client.delete(f"/api/trips/{plan_id}").status_code == 200
    assert client.get(f"/api/trips/{plan_id}").status_code == 404


def test_over_budget_triggers_revisions_then_asks_the_traveller(client):
    steps, final = make_plan(client, budget=9000, style="luxury")
    plan = final["plan"]
    titles = [s["title"] for s in steps]
    assert any("Lowered accommodation" in t or "Even budget stays" in t for t in titles)
    assert any(t.startswith("Over budget by") and "biggest costs" in t for t in titles)
    assert any(t.startswith("Revision 1:") for t in titles) and any(t.startswith("Revision 2:") for t in titles)
    assert sum(1 for s in steps if s["agent"] == "Itinerary Architect" and s["kind"] == "agent") == 3
    assert plan["status"] == "needs_input" and plan["budget"]["withinBudget"] is False
    labels = [o["label"] for o in plan["needsInput"]["options"]]
    assert any(l.startswith("Raise budget") for l in labels) and "Keep this plan" in labels
    # Human in the loop: the traveller keeps the plan.
    _s, accepted = stream(client.post(f"/api/trips/{plan['id']}/accept"))
    assert accepted["plan"]["status"] == "ready" and accepted["plan"]["needsInput"] is None


def test_missing_destination_asks_with_ideas(client):
    _s, final = stream(client.post("/api/trips", json={"prompt": "something relaxing by the beach for 2"}))
    assert final["type"] == "result" and "plan" not in final
    assert final["needsInput"]["question"].startswith("Where would you like to go")
    assert all("destination" in o["patch"] for o in final["needsInput"]["options"])


def test_unknown_destination_asks_again(client):
    _s, final = stream(client.post("/api/trips", json={**BASE_REQUEST, "destination": "Nowhereville"}))
    assert "couldn't confidently identify" in final["needsInput"]["question"]


def test_free_text_request(client):
    steps, final = stream(client.post("/api/trips", json={
        "prompt": "Plan 2 days in Jaipur for 3 people from 10 Dec, love museums, relaxed"}))
    plan = final["plan"]
    assert plan["days"] == 2 and plan["travellers"] == 3 and plan["pace"] == "relaxed"
    assert "culture" in plan["interests"]
    assert any(s["title"] == "Understood the request (rules)" for s in steps)


def test_validation_errors_are_readable(client):
    response = client.post("/api/trips", json={**BASE_REQUEST, "currency": "XYZ"})
    assert response.status_code == 422 and "unsupported currency" in response.get_json()["error"]["message"]
    response = client.post("/api/trips", json={**BASE_REQUEST, "endDate": "2026-12-01"})
    assert response.status_code == 422 and "end date" in response.get_json()["error"]["message"]


def test_past_dates_ask_for_new_dates(client):
    _s, final = stream(client.post("/api/trips", json={**BASE_REQUEST, "startDate": "2026-11-01",
                                                      "endDate": "2026-11-03"}))
    assert "in the past" in final["needsInput"]["question"]


def test_rainy_day_starts_indoors(client, replay, monkeypatch):
    import conftest

    original = conftest.load

    def wetter(name):
        data = original(name)
        if name == "forecast_jaipur.json":
            data["daily"]["precipitation_probability_max"] = [0, 85, 12, 2]
            data["daily"]["weather_code"] = [3, 63, 2, 0]
        return data

    monkeypatch.setattr(conftest, "load", wetter)
    _s, final = make_plan(client)
    day2 = final["plan"]["itinerary"][1]
    assert day2["weather"]["wet"] is True and "indoor places first" in day2["note"]
    assert [i for i in day2["items"] if i["kind"] == "visit"][0]["indoor"] is True
    assert any(r["title"] == "Carry rain gear" for r in final["plan"]["recommendations"])
