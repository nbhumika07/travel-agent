from conftest import BASE_REQUEST, stream


def test_booking_records(client):
    plan = stream(client.post("/api/trips", json=BASE_REQUEST))[1]["plan"]
    url = "/api/trips/" + plan["id"]
    path = url + "/bookings"
    entry = dict(key="stay1", category="Hotels", name="Test", status="Considering", reference="private123")
    assert client.get(path).json == {"items":[]}
    assert client.post(path, json=dict(entry, link="javascript:x")).status_code == 422
    assert client.post(path, json=entry).json["items"][0]["reference"] == "private123"
    stream(client.post(url + "/edit", json=dict(action="rename", value="New title", version=1)))
    assert client.get(path).json["items"][0]["reference"] == "private123"
    assert b"private123" not in client.get(url).data
    rows = client.post(path, json=dict(entry, status="Booked")).json["items"]
    assert len(rows) == 1 and rows[0]["status"] == "Booked"
    assert client.post(path, json=dict(entry, remove=True)).json["items"] == []


def test_agency_filter(monkeypatch):
    from services import osm_service as osm
    agency = osm._place("node", 23, 12, 77, "shop", "travel_agency", "Test", {"phone": "1234567"}, None)
    monkeypatch.setattr(osm, "_nominatim", lambda *args: [agency, {"agency": False}])
    assert osm.travel_agencies(12, 77) == [agency]


def test_exact_provider_matching(monkeypatch):
    from services.providers import reservation_url
    monkeypatch.setenv("YATRA_PROVIDER_LINKS", '{"osm:n1":"https://example.org/rooms/123"}')
    assert reservation_url("osm:n1", {}) == "https://example.org/rooms/123"
    assert reservation_url("osm:n2", {"booking:website":"javascript:x"}) is None
