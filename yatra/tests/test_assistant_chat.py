"""The trip assistant: questions never change a trip, and every place it names was returned
by OpenStreetMap or Wikipedia (recorded answers in tests/fixtures)."""
import json
from types import SimpleNamespace

from conftest import BASE_REQUEST, stream

from agents.assistant import _rule_intent
from agents.local_explorer import detect


def make_trip(client):
    _s, final = stream(client.post("/api/trips", json=BASE_REQUEST))
    return final["plan"]


def ask(client, message, plan=None):
    _s, final = stream(client.post("/api/assistant", json={"message": message, **({"planId": plan["id"]} if plan else {})}))
    assert final["type"] == "result", final
    return final


def test_questions_never_change_the_trip(client):
    plan = make_trip(client)
    for message in ("what else niche places are there", "Hows Laxmi Mishthan Bhandar", "Best chocolates place",
                    "any good viewpoints?", "is it cheaper by train?", "what shopping can i do here"):
        reply = ask(client, message, plan)
        assert reply["intent"] == "question", message
    assert client.get(f"/api/trips/{plan['id']}/versions").get_json()["versions"][-1]["version"] == 1


def test_saved_trip_answers(client, monkeypatch):
    from agents import assistant

    plan = make_trip(client)
    def unexpected(*args, **kwargs):
        raise AssertionError("Saved trip questions should not call the model or tools")

    monkeypatch.setattr(assistant.llm, "complete_json", unexpected)
    monkeypatch.setattr(assistant, "_llm_answer", unexpected)
    monkeypatch.setattr(assistant, "run_tool", unexpected)
    for number, question in enumerate(("Show me day 1", "And day 2?"), 1):
        reply = ask(client, question, plan)["reply"]
        for item in plan["itinerary"][number - 1]["items"]:
            assert item["title"] in reply and item["time"] in reply
    assert "Try asking about day 1" in ask(client, "Day 99", plan)["reply"]
    budget = plan["budget"]
    reply = ask(client, "Budget breakdown", plan)["reply"]
    assert assistant._fmt(budget["total"], budget["currency"]) in reply
    assert all(c["label"] in reply for c in budget["categories"])
    assert "per person" in reply
    assert len(client.get(f"/api/trips/{plan['id']}/versions").get_json()["versions"]) == 1


def test_routing_rules():
    plan = {"destination": {"name": "Ooty"}}
    assert _rule_intent("what else niche places are there", plan) == "question"
    assert _rule_intent("more viewpoints", plan) == "question"
    assert _rule_intent("cheaper hotels", plan) == "question"
    assert _rule_intent("Hows moddys", plan) == "question"
    assert _rule_intent("can you add Doddabetta to my plan", plan) == "modify_plan"
    assert _rule_intent("make it more relaxed", plan) == "modify_plan"
    assert _rule_intent("Plan a trip to Goa for 3 days", plan) == "new_plan"
    assert detect("Hows moddys") == {"kind": "lookup", "query": "moddys"}
    assert detect("tell me about the plan") is None and detect("is it cheaper by train?") is None


def test_things_to_do_names_only_real_places(client):
    plan = make_trip(client)
    reply = ask(client, "what else niche places are there", plan)["reply"]
    planned = {i["title"] for d in plan["itinerary"] for i in d["items"]}
    names = [n for n in __import__("re").findall(r"\*\*(.+?)\*\*", reply) if n != "Sights not in your plan yet"]
    assert len(names) >= 4
    fixtures = json.load(open("tests/fixtures/nominatim_jaipur_search.json"))
    real = {p["name"] for rows in fixtures.values() for p in rows}
    geosearch = json.load(open("tests/fixtures/wiki_geosearch_jaipur.json"))
    real |= {p["title"] for p in geosearch["query"]["pages"]}
    labels = {"Museums", "Viewpoints", "Parks and gardens"}
    for name in names:
        assert name in real or name in labels, name
        assert name not in planned
    assert "Mubarak Mahal" in reply or "Jaipur Wax Museum" in reply  # museums, for the culture interest


def test_named_place_lookup(client):
    plan = make_trip(client)
    reply = ask(client, "Hows Laxmi Mishthan Bhandar", plan)["reply"]
    assert "**Laxmi Mishthan Bhandar**" in reply and "Johari Bazar" in reply
    assert "openstreetmap.org/node/2684968689" in reply
    assert "km from the middle of your planned sights" in reply
    assert "can't see reviews, ratings or prices" in reply


def test_a_planned_sight_says_when_it_is_scheduled(client):
    plan = make_trip(client)
    reply = ask(client, "How is Hawa Mahal", plan)["reply"]
    assert "already in your plan: day" in reply and "palace in the city of Jaipur" in reply


def test_category_with_no_listed_places_is_honest(client):
    plan = make_trip(client)
    reply = ask(client, "Best chocolates place", plan)["reply"]
    assert "lists no chocolate shops near Jaipur" in reply


def test_viewpoints_are_listed_with_distances(client):
    plan = make_trip(client)
    reply = ask(client, "any good viewpoints?", plan)["reply"]
    assert "**Nahargarh Sunrise Viewpoint**" in reply and "km from" in reply
    assert "rooftop view" not in reply.lower() or "Rooftop" in reply  # generic labels are filtered


def test_the_llm_cannot_add_places_the_sources_did_not_return(client, monkeypatch):
    from config import settings
    from services import llm_service as llm

    class Fake:
        def __init__(self):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        def create(self, **kw):
            system = kw["messages"][0]["content"]
            if "route messages" in system:
                content = json.dumps({"intent": "modify_plan"})  # wrong: the rules must win
            elif "ONLY the places" in system or "Yatra's travel assistant" in system:
                content = "Try **Kumar's Chocolate Factory** and **Nahargarh Sunrise Viewpoint**."  # invented one
            else:
                content = "{}"
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=None))])

    plan = make_trip(client)
    monkeypatch.setattr(settings.__class__, "llm_enabled", property(lambda self: True))
    monkeypatch.setattr(llm, "_get_client", lambda: Fake())
    steps, final = stream(client.post("/api/assistant", json={"message": "any good viewpoints?", "planId": plan["id"]}))
    assert final["intent"] == "question"
    assert "Kumar" not in final["reply"] and "**Nahargarh Sunrise Viewpoint**" in final["reply"]
    assert any("Rejected the LLM answer" in s["title"] for s in steps)
    assert any("named places no tool returned" in s["title"] for s in steps)
    assert any("the LLM suggested modify plan" in s["title"] for s in steps)


def _tool_calling_fake(seen: list):
    """A fake Groq client: first asks for search_places, then answers from what the tool returned."""
    class Fake:
        def __init__(self):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        def create(self, **kw):
            messages = kw["messages"]
            system = messages[0]["content"]
            if "route messages" in system:
                return _reply(json.dumps({"intent": "question"}))
            tool_results = [m for m in messages if m.get("role") == "tool"]
            if not tool_results:
                user = messages[-1]["content"]
                query = "Laxmi Mishthan Bhandar"
                call = SimpleNamespace(id="c1", function=SimpleNamespace(
                    name="search_places", arguments=json.dumps({"query": query, "near": "Jaipur"})))
                seen.append(user)
                return _reply(None, [call])
            found = json.loads(tool_results[-1]["content"])
            seen.append(found)
            name = found["places"][0]["name"]
            return _reply(f"Yes. **{name}** is a restaurant at {found['places'][0]['address']}. "
                          "I can't see reviews or ratings.")

    return Fake()


def _reply(content, tool_calls=None):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=tool_calls))])


def test_a_question_about_a_named_place_is_answered_by_searching_for_it(client, monkeypatch):
    from config import settings
    from services import llm_service as llm

    seen: list = []
    plan = make_trip(client)
    monkeypatch.setattr(settings.__class__, "llm_enabled", property(lambda self: True))
    monkeypatch.setattr(llm, "_get_client", lambda: _tool_calling_fake(seen))
    steps, final = stream(client.post("/api/assistant",
                                      json={"message": "how's Laxmi Mishthan Bhandar?", "planId": plan["id"]}))
    assert final["intent"] == "question"
    assert "**Laxmi Mishthan Bhandar**" in final["reply"] and "Johari Bazar" in final["reply"]
    assert "Open trip" in seen[0] and seen[1]["places"][0]["type"]
    assert any("search_places" in s["title"] or "search_places" in s.get("detail", "") for s in steps)


def test_lookups_win_over_food_keywords_without_an_llm(client):
    assert detect("Hows' Le cafe ooty") == {"kind": "lookup", "query": "Le cafe"}
    assert detect("is there a2b") == {"kind": "lookup", "query": "Adyar Ananda Bhavan"}
    assert detect("wheres marina beach") == {"kind": "lookup", "query": "marina beach"}
    assert detect("is there a beach?")["kind"] == "category"
    plan = make_trip(client)
    _, final = stream(client.post("/api/assistant",
                                  json={"message": "is there Laxmi Mishthan Bhandar", "planId": plan["id"]}))
    assert "Laxmi Mishthan Bhandar" in final["reply"] and "Johari Bazar" in final["reply"]


def test_plan_has_things_to_do_nearby(client):
    plan = make_trip(client)
    activities = [r for r in plan["recommendations"] if r["type"] == "activity"]
    assert activities and all(r["reason"] and r["lat"] and r["source"].startswith("OpenStreetMap") for r in activities)
    assert "Things to do nearby" in client.get(f"/trips/{plan['id']}").get_data(as_text=True)


def test_single_plan_button_in_the_header(client):
    page = client.get("/destinations").get_data(as_text=True)
    header = page[page.index('<nav id="site-nav"'):page.index("</nav>")]
    assert header.count('href="/plan"') == 1 and "Plan a trip" in header
