"""Modifying an existing plan."""
from conftest import BASE_REQUEST, stream


def create(client, **overrides):
    _s, final = stream(client.post("/api/trips", json={**BASE_REQUEST, **overrides}))
    return final["plan"]


def revise(client, plan, instruction):
    return stream(client.post(f"/api/trips/{plan['id']}/versions", json={"instruction": instruction}))


def visits(plan):
    return [i for d in plan["itinerary"] for i in d["items"] if i["kind"] == "visit"]


def test_make_it_cheaper(client):
    plan = create(client, style="luxury", budget=None)
    steps, final = revise(client, plan, "Make it cheaper please")
    new = final["plan"]
    assert new["version"] == 2 and new["style"] == "mid"
    assert new["budget"]["total"] < plan["budget"]["total"]
    assert any(s["title"] == "Reused research from the previous version" for s in steps)
    assert new["history"][-1]["instruction"] == "Make it cheaper please"


def test_add_a_day(client):
    plan = create(client)
    _s, final = revise(client, plan, "add a day")
    assert final["plan"]["days"] == 4 and final["plan"]["endDate"] == "2026-12-13"


def test_remove_a_place(client):
    plan = create(client)
    target = visits(plan)[0]
    _s, final = revise(client, plan, f"skip {target['title']}")
    assert target["placeId"] not in {v["placeId"] for v in visits(final["plan"])}


def test_more_relaxed(client):
    plan = create(client)
    _s, final = revise(client, plan, "make it more relaxed")
    assert final["plan"]["pace"] == "relaxed"
    assert len(visits(final["plan"])) < len(visits(plan))


def test_add_interest_redoes_research(client):
    plan = create(client, interests=["heritage"])
    steps, final = revise(client, plan, "add more temples")
    assert "spiritual" in final["plan"]["interests"]
    assert not any(s["title"] == "Reused research from the previous version" for s in steps)


def test_unclear_instruction_asks_back(client):
    plan = create(client)
    _s, final = revise(client, plan, "hmm not sure")
    assert "plan" not in final and final["needsInput"]["options"]
    # the stored plan is unchanged
    assert client.get(f"/api/trips/{plan['id']}").get_json()["version"] == 1


def test_change_dates(client):
    plan = create(client)
    _s, final = revise(client, plan, "move it to 11 Dec")
    assert final["plan"]["startDate"] == "2026-12-11" and final["plan"]["days"] == 3


def test_add_a_recommended_place(client):
    plan = create(client)
    suggestion = next(r for r in plan["recommendations"] if r["type"] == "place")
    _s, final = revise(client, plan, f"Add {suggestion['title']} to the plan")
    assert suggestion["placeId"] in {v["placeId"] for v in visits(final["plan"])}
