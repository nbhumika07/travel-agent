"""Destination resolution: aliases, spelling, ambiguity, regions and several places, and that
every agent works on the one verified place. Live map answers are replayed from
fixtures/nominatim_places.json (recorded 2026-12-10)."""
from __future__ import annotations

import pytest

from conftest import BASE_REQUEST, stream
from services import destination_resolver as resolver


def resolved(text: str) -> dict:
    result = resolver.resolve(text)
    assert result["status"] == "resolved", result
    return result["place"]


# ---- 1-7: verified names --------------------------------------------------------------

@pytest.mark.parametrize("typed, expected, kind", [
    ("Bengaluru", "Bengaluru", "name"),            # 1
    ("Bangalore", "Bengaluru", "former name"),     # 2 (Bangalore and Bengaluru are the same place)
    ("BLR", "Bengaluru", "airport code"),          # 3
    ("blr", "Bengaluru", "airport code"),
    ("Bombay", "Mumbai", "former name"),           # 4
    ("Madras", "Chennai", "former name"),          # 5
    ("Calcutta", "Kolkata", "former name"),        # 6
    ("Pink City", "Jaipur", "nickname"),           # 7
    ("the pink city", "Jaipur", "nickname"),
    ("Delhi", "New Delhi", "short form"),
    ("Ooty", "Ooty", "short form"),
    ("Coorg", "Coorg", "local name"),
])
def test_aliases_resolve_to_the_same_verified_place(typed, expected, kind):
    place = resolved(typed)
    assert place["name"] == expected and place["matchedBy"] == kind
    assert place["confidence"] == "high" and place["input"] == typed
    assert place["lat"] and place["lon"] and place["id"]


def test_bangalore_and_bengaluru_share_one_id():
    assert resolved("Bangalore")["id"] == resolved("Bengaluru")["id"] == resolved("BLR")["id"]


# ---- 8: ambiguous names ----------------------------------------------------------------

def test_a_name_shared_by_two_real_places_is_never_picked_silently():
    result = resolver.resolve("Bilaspur")
    assert result["status"] == "choose" and result["confidence"] == "low" and result["place"] is None
    labels = [c["label"] for c in result["candidates"]]
    assert labels[:2] == ["Bilaspur — Chhattisgarh, India", "Bilaspur — Himachal Pradesh, India"]
    assert all(c["ref"] for c in result["candidates"])


def test_a_likely_place_with_a_real_alternative_is_confirmed():
    result = resolver.resolve("Hamirpur")
    assert result["status"] == "confirm" and result["confidence"] == "medium"
    assert result["place"]["label"] == "Hamirpur — Uttar Pradesh, India"
    assert "Hamirpur — Himachal Pradesh, India" in [c["label"] for c in result["candidates"]]


def test_a_catalogue_name_with_a_known_namesake_is_confirmed():
    result = resolver.resolve("Aurangabad")
    assert result["status"] == "confirm" and result["place"]["region"] == "Maharashtra"
    assert {c["region"] for c in result["candidates"]} == {"Maharashtra", "Bihar"}


def test_a_shared_nickname_asks_which_place():
    result = resolver.resolve("Queen of the Hills")
    assert result["status"] == "choose"
    assert [c["name"] for c in result["candidates"]] == ["Shimla", "Mussoorie", "Darjeeling"]


def test_the_choice_comes_back_exactly_as_chosen():
    hp = next(c for c in resolver.resolve("Bilaspur")["candidates"] if c["region"] == "Himachal Pradesh")
    again = resolver.resolve("Bilaspur", ref=hp["ref"])
    assert again["status"] == "resolved" and again["place"]["region"] == "Himachal Pradesh"
    assert again["place"]["id"] == hp["id"] and again["matchedBy"] == "your choice"
    assert resolver.from_ref("garbage|x") is None


# ---- 9: spelling mistakes ---------------------------------------------------------------

@pytest.mark.parametrize("typed, expected", [
    ("Banglore", "Bengaluru"), ("Jaipure", "Jaipur"), ("Rishikes", "Rishikesh"), ("Darjling", "Darjeeling"),
])
def test_clear_misspellings_are_corrected(typed, expected):
    place = resolved(typed)
    assert place["name"] == expected and place["matchedBy"] == "spelling"


def test_a_less_certain_spelling_is_confirmed_first():
    result = resolver.resolve("Udaypur")
    assert result["status"] == "confirm" and result["place"]["name"] == "Udaipur"


# ---- 10-11: several places, regions -------------------------------------------------------

def test_reading_several_places_and_nearby_requests():
    assert resolver.read_request("Plan a trip covering Mysore and Coorg") == {"kind": "multi",
                                                                             "names": ["Mysore", "Coorg"]}
    assert resolver.read_request("Take me somewhere near Mumbai") == {"kind": "nearby", "anchor": "Mumbai"}
    assert resolver.read_request("weekend getaways from Bangalore")["kind"] == "nearby"
    # "from X" alone is the origin, and "around X" is X itself.
    assert resolver.read_request("Plan a 3-day Jaipur trip from Ahmedabad")["kind"] is None
    assert resolver.read_request("Three days around the Pink City")["kind"] is None


@pytest.mark.parametrize("typed, region, inside", [
    ("Himachal", "Himachal Pradesh", {"Shimla", "Manali"}),
    ("down south", "South India", {"Bengaluru", "Kochi", "Chennai"}),
    ("Kerala", "Kerala", {"Kochi", "Munnar"}),
    ("Ladakh", "Ladakh", {"Leh"}),
])
def test_regions_are_not_treated_as_one_city(typed, region, inside):
    result = resolver.resolve(typed)
    assert result["status"] == "region" and result["place"]["name"] == region
    assert inside <= {c["name"] for c in result["candidates"]}


def test_a_region_named_in_a_sentence_is_found():
    assert resolver.region_in("A budget-friendly trip down south") == "down south"
    assert resolver.region_in("Somewhere peaceful in Himachal") == "himachal"


# ---- 12: state and country given --------------------------------------------------------

def test_a_name_with_state_and_country():
    assert resolved("Manali, Himachal Pradesh, India")["name"] == "Manali"
    bihar = resolved("Aurangabad, Bihar")
    assert bihar["region"] == "Bihar" and not bihar["id"].startswith("catalog:")


def test_a_state_that_does_not_match_offers_the_real_place():
    result = resolver.resolve("Manali, Kerala")
    assert result["status"] == "choose" and "couldn't find Manali in Kerala" in result["message"]
    assert result["candidates"][0]["region"] == "Himachal Pradesh"


# ---- 14: unknown ----------------------------------------------------------------------

def test_an_unknown_place_is_reported_not_guessed():
    result = resolver.resolve("Xyzzyqwe")
    assert result["status"] == "unknown" and result["place"] is None and result["candidates"] == []


def test_search_suggestions_carry_state_and_country():
    labels = [s["label"] for s in resolver.suggest("jaip")]
    assert labels[0] == "Jaipur — Rajasthan, India"
    bombay = resolver.suggest("bomb")[0]
    assert bombay["label"] == "Mumbai — Maharashtra, India" and "Bombay" in bombay["matched"]
    assert resolver.suggest("udaypur")[0]["name"] == "Udaipur"  # typo


# ---- planning: the planner asks, and every agent gets the same place --------------------------

def _plan(client, **request):
    return stream(client.post("/api/trips", json={**BASE_REQUEST, "origin": None, **request}))


def test_ambiguous_destination_asks_before_any_agent_runs(client):
    steps, final = _plan(client, destination="Bilaspur")
    assert final["needsInput"]["question"].endswith("Which location did you mean?")
    labels = [o["label"] for o in final["needsInput"]["options"]]
    assert "Bilaspur — Himachal Pradesh, India" in labels
    assert not [e for e in final["agentEvents"] if e["agent"] not in ("Travel Planner", "Orchestrator")
                and e.get("status") == "running"]
    assert all(o["patch"]["destinationRef"] for o in final["needsInput"]["options"])


def test_every_agent_works_on_the_chosen_place(client, monkeypatch):
    from services import wikipedia_service as wiki, weather_service as weather

    seen = {"attractions": [], "weather": []}
    real_attractions, real_forecast = wiki.attractions, weather.forecast

    def spy_attractions(lat, lon, *args, **kwargs):
        seen["attractions"].append((round(lat, 3), round(lon, 3)))
        return real_attractions(lat, lon, *args, **kwargs)

    def spy_forecast(lat, lon, *args, **kwargs):
        seen["weather"].append((round(lat, 3), round(lon, 3)))
        return real_forecast(lat, lon, *args, **kwargs)

    monkeypatch.setattr(wiki, "attractions", spy_attractions)
    monkeypatch.setattr(weather, "forecast", spy_forecast)
    _s, asked = _plan(client, destination="Bilaspur")
    option = next(o for o in asked["needsInput"]["options"] if "Himachal" in o["label"])
    steps, final = _plan(client, **option["patch"])
    plan = final["plan"]
    assert plan["destination"]["region"] == "Himachal Pradesh" and plan["destination"]["id"] == "osm:r364166"
    assert set(seen["attractions"]) == {(31.338, 76.761)}  # the researcher used the verified coordinates
    assert set(seen["weather"]) == {(31.338, 76.761)}
    assert any("Destination verified: Bilaspur — Himachal Pradesh, India" in s["title"] for s in steps)


def test_prompt_with_alias_plans_the_right_city(client):
    steps, final = stream(client.post("/api/trips", json={"prompt": "3 days around the Pink City for 2 people from 2026-12-12"}))
    assert final["plan"]["destination"]["name"] == "Jaipur"
    assert final["plan"]["destination"]["matchedBy"] in ("nickname", "name")


def test_several_places_are_not_merged_into_one(client):
    _s, final = stream(client.post("/api/trips", json={"prompt": "Plan a trip covering Mysore and Coorg"}))
    assert "Mysuru and Coorg" in final["needsInput"]["question"]
    assert [o["label"] for o in final["needsInput"]["options"]] == ["Mysuru — Karnataka, India", "Coorg — Karnataka, India"]


def test_nearby_request_offers_places_with_distances(client):
    _s, final = stream(client.post("/api/trips", json={"prompt": "Take me somewhere near Mumbai for a weekend"}))
    labels = [o["label"] for o in final["needsInput"]["options"]]
    assert labels[0].startswith("Pune — ") and labels[0].endswith("km away")
    assert labels[-1] == "Mumbai itself"


def test_region_in_a_sentence_asks_which_place(client):
    _s, final = stream(client.post("/api/trips", json={"prompt": "A budget-friendly trip down south for 4 days"}))
    assert final["needsInput"]["question"].startswith("South India covers several places")


def test_origin_and_destination_that_are_the_same_place(client):  # 13
    _s, final = _plan(client, destination="Bengaluru", origin="Bangalore")
    assert "are both Bengaluru" in final["needsInput"]["question"]


def test_conflicting_destinations_ask_which_one(client):  # 15
    _s, final = stream(client.post("/api/trips", json={"destination": "Goa", "prompt": "5 days in Jaipur for 2"}))
    question = final["needsInput"]["question"]
    assert "Goa" in question and "Jaipur" in question
    assert [o["label"] for o in final["needsInput"]["options"]] == ["Goa", "Jaipur"]


def test_search_endpoint_returns_location_context(client):
    found = client.get("/api/destinations/suggest?q=calcut").get_json()["suggestions"]
    assert found[0]["label"] == "Kolkata — West Bengal, India"


def test_changing_the_destination_resolves_the_new_name(client):
    from test_revisions import revise

    _s, first = _plan(client, destination="Jaipur")
    _s, final = revise(client, first["plan"], "change the destination to Bombay")
    assert final["plan"]["destination"]["name"] == "Mumbai"
    assert final["plan"]["destination"]["id"] == "catalog:mumbai"


def test_a_sight_inside_another_is_folded_into_that_visit():
    from agents.itinerary_architect import _merge_parts

    palace = {"id": "a", "name": "City Palace, Jaipur", "category": "palace", "lat": 26.9257, "lon": 75.8236,
              "description": "A royal residence."}
    museum = {"id": "b", "name": "Mubarak Mahal", "category": "museum", "lat": 26.9259, "lon": 75.8238,
              "description": "A textile museum located within the City Palace complex."}
    temple = {"id": "c", "name": "Govind Dev Ji Temple", "category": "religious", "lat": 26.9288, "lon": 75.824,
              "description": "A temple located within the City Palace complex."}
    far = {"id": "d", "name": "Amber Museum", "category": "museum", "lat": 26.98, "lon": 75.85,
           "description": "Located within the City Palace of another town."}
    kept, merged = _merge_parts([palace, museum, temple, far], "Jaipur")
    assert [p["id"] for p in kept] == ["a", "c", "d"]
    assert kept[0]["alsoHere"] == ["Mubarak Mahal"] and merged == [("Mubarak Mahal", "City Palace, Jaipur")]
    assert "alsoHere" not in palace  # research data isn't changed


def test_more_ideas_are_varied():
    from agents.recommendation_agent import _varied

    temples = [{"name": f"T{i}", "category": "religious"} for i in range(4)]
    picks = _varied(temples + [{"name": "M", "category": "museum"}], per_category=2)
    assert [p["name"] for p in picks] == ["T0", "T1", "M"]
