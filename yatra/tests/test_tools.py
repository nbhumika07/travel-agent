"""Tools: real-response parsing, classification, estimates."""
from datetime import date

from agents.parsing import parse_request
from services import catalog_service as catalog, budget_service as costs, geo_service as geo, weather_service as weather, wikipedia_service as wiki


def test_catalogue_places_use_verified_coordinates(replay):
    jaipur = geo.geocode("jaipur")
    assert jaipur["countryCode"] == "IN" and abs(jaipur["lat"] - 26.915) < 0.01
    manali = geo.geocode("Manali")  # not the Chennai suburb the geocoder returns first
    assert manali["region"] == "Himachal Pradesh" and manali["lat"] > 32
    goa = geo.geocode("panaji")
    assert goa["name"] == "Goa" and abs(goa["lat"] - 15.5) < 0.1 and goa["searchCentres"]
    assert geo.geocode("Bangalore")["name"] == "Bengaluru"
    assert not replay.calls  # no network needed for catalogue places


def test_other_places_come_from_wikipedia_search():
    lonavala = geo.geocode("lonavala")
    assert lonavala["name"] == "Lonavala" and lonavala["countryCode"] == "IN" and lonavala["region"] == "Maharashtra"
    kasol = geo.geocode("Kasol")  # its article has no coordinates: Parvati Valley's position is used
    assert kasol["name"] == "Kasol" and kasol["countryCode"] == "IN" and kasol["region"] == "Himachal Pradesh"
    assert geo.geocode("Paris")["countryCode"] == "FR"


def test_states_are_regions_with_suggestions():
    kerala = geo.geocode("Kerala")
    assert kerala["kind"] == "region"
    assert {"Kochi", "Munnar", "Alleppey"} <= set(kerala["suggestions"])


def test_unknown_place_is_none():
    assert geo.geocode("Nowhereville") is None


def test_attractions_keep_sights_and_drop_non_visitable_pages():
    places = wiki.attractions(26.9196, 75.7878, exclude_title="Jaipur", interests=["heritage"])
    names = {p["name"]: p for p in places}
    for sight in ("Hawa Mahal", "Nahargarh Fort", "Albert Hall Museum", "City Palace, Jaipur",
                  "Govind Dev Ji Temple", "Jaipur Zoo"):
        assert sight in names, sight
    for junk in ("St Xavier's School, Jaipur", "Sawai Man Singh Hospital", "Jaipur Lok Sabha constituency",
                 "Bais Godam railway station", "Jaipur bombings", "Dhundhar", "LMB Hotel", "Jaipur"):
        assert junk not in names, junk
    # Two articles for the same observatory 30 m apart become one place.
    assert sum(1 for n in names if n.startswith("Jantar Mantar")) == 1
    assert names["Nahargarh Fort"]["category"] == "fort"
    assert names["Albert Hall Museum"]["indoor"] is True
    # Heritage interest ranks forts/palaces above the zoo.
    assert places.index(names["Nahargarh Fort"]) < places.index(names["Jaipur Zoo"])


def test_wikipedia_intro_is_cleaned():
    card = wiki.destination_info("Jaipur")
    assert card["extract"].startswith("Jaipur is the capital")
    assert "IPA" not in card["extract"] and "[" not in card["extract"]


def test_forecast_inside_and_outside_the_window():
    today = date(2026, 12, 8)
    inside = weather.forecast(26.9, 75.8, date(2026, 12, 10), date(2026, 12, 12), today)
    assert inside["available"] and [d["date"] for d in inside["days"]] == ["2026-12-10", "2026-12-11", "2026-12-12"]
    # Drizzle with a 2% chance of rain is not a wet day for planning purposes.
    assert inside["days"][1]["summary"] == "Light drizzle" and inside["days"][1]["wet"] is False
    later = weather.forecast(26.9, 75.8, date(2027, 2, 10), date(2027, 2, 12), today)
    assert later["available"] is False and "16 days" in later["reason"]


def test_costs_use_catalogue_rates_where_available():
    rate = costs.room_rate("Jaipur", "IN", "mid", "INR")
    assert rate["source"] == "catalogue" and 4000 < rate["amount"] < 6000
    assert costs.room_rate("Lisbon", "PT", "mid", "INR")["source"] == "estimate"


def test_estimate_adds_up():
    est = costs.estimate(destination="Jaipur", country_code="IN", days=3, travellers=2, style="mid",
                         currency="INR", activity_fees_inr=900, local_km_per_day=[10, 8, 4], origin_km=550)
    assert est["total"] == sum(c["amount"] for c in est["categories"])
    assert est["categories"][0]["key"] == "travel" and "flight" in est["categories"][0]["basis"]


def test_parse_request_sentence():
    got = parse_request("Plan a 3-day trip to Jaipur from Ahmedabad for 2 people under ₹30,000, "
                        "we love forts and street food, relaxed pace", date(2026, 12, 8))
    assert got["destination"] == "Jaipur" and got["origin"] == "Ahmedabad"
    assert got["days"] == 3 and got["travellers"] == 2 and got["budget"] == 30000
    assert "heritage" in got["interests"] and "food" in got["interests"] and got["pace"] == "relaxed"


def test_parse_request_dates_and_aliases():
    got = parse_request("Weekend in Goa from 12 Dec to 13 Dec, budget 25k, couple", date(2026, 12, 8))
    assert got["destination"] == "Goa"
    assert str(got["startDate"]) == "2026-12-12" and str(got["endDate"]) == "2026-12-13"
    assert got["budget"] == 25000 and got["travellers"] == 2


def test_recommend_destinations_by_interest():
    picks = catalog.recommend_destinations(["beaches", "relaxation"], exclude=["Goa"])
    assert picks and all("beaches" in p["matched"] or "relaxation" in p["matched"] for p in picks)
    assert "Goa" not in [p["name"] for p in picks]


def test_parse_route_lowercase_and_budget_amounts():
    today = date(2026, 12, 9)
    got = parse_request("Bangalore to Mysore weekend", today)
    assert got["origin"] == "Bengaluru" and got["destination"] == "Mysuru" and got["days"] == 2
    got = parse_request("weekend getaway from pune to lonavala", today)
    assert got["origin"] == "Pune" and got["destination"] == "Lonavala"
    assert parse_request("trip to kasol for 4 days", today)["destination"] == "Kasol"
    assert "style" not in parse_request("trip to ooty in 3 days, budget 20000", today)
    assert parse_request("a cheap trip to manali", today)["style"] == "budget"
    assert "destination" not in parse_request("plan a trip to the mountains", today)


def test_local_travel_minutes_are_realistic():
    assert geo.local_travel_minutes(0) == 10
    assert 15 <= geo.local_travel_minutes(4) <= 30
    assert geo.local_travel_minutes(30) < 90
