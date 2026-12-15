from services import map_service as maps
from utils.errors import ToolError


def test_google_route_and_matrix(client,monkeypatch):
    def google(method,payload,fields):
        if "Matrix" in method:
            return [{"originIndex":0,"destinationIndex":0,"condition":"ROUTE_EXISTS","duration":"121s"}]
        assert payload["travelMode"]=="WALK"
        return {"routes":[{"distanceMeters":1200,"duration":"600s",
              "polyline":{"geoJsonLinestring":{"coordinates":[[77,12],[77,12.01]]}}}]}
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY","server-test-only")
    monkeypatch.setattr(maps,"google_request",google)
    points=[[12,77],[12.01,77]]
    result=client.post("/api/maps/route",json=dict(mode="WALK",points=points,google=True))
    assert result.json["routes"]==[dict(provider="Google Routes",geometry=points,km=1.2,minutes=10)]
    assert result.headers["Cache-Control"]=="no-store"
    assert maps.matrix_minutes(points,"WALK")=={0:3}
    assert b"server-test-only" not in client.get("/destinations/Jaipur").data


def test_google_failure(client,monkeypatch):
    def fail(*args):
        raise ToolError("offline")
    monkeypatch.setattr(maps,"google_request",fail)
    monkeypatch.setattr(maps.routing_service,"route",lambda ps:dict(km=4,legs=[dict(osrmMinutes=7)],geometry=ps))
    def post(mode,lat=12):
        return client.post("/api/maps/route",json=dict(mode=mode,points=[[lat,77],[13,77]],google=True))
    assert post("DRIVE").json["routes"][0]["provider"]=="OSRM"
    for mode in ["WALK","TRANSIT","BICYCLE"]:
        assert post(mode).json["routes"]==[]
    assert post("DRIVE",91).status_code==422
    assert post("FLY").status_code==422



def test_offer_rules(tmp_path, monkeypatch):
    import json
    from services.stay_offers import offers
    file=tmp_path/"quotes.json"
    monkeypatch.setenv("YATRA_OFFERS_FILE",str(file))
    plan=dict(local={"stays":[dict(id="osm:n1",name="Test",lat=12,lon=77)]},days=2,startDate="2030-01-01",
              endDate="2030-01-02",travellers=2,budget={"currency":"INR"})
    o=dict(name="Test",osmId="osm:n1",lat=12,lon=77,provider="test",propertyId="1",checkin=plan["startDate"],
           checkout=plan["endDate"],guests=2,currency="INR",total=1000,taxIncluded=True,available=True,
           retrieved="2020-01-01T00:00:00Z",expires="2099-01-02T00:00:00Z",terms="Refundable",
           url="https://example.org/property/1")
    file.write_text(json.dumps([o,o,dict(o,provider="test2",total=800),dict(o,provider="bad",lat=13),
          dict(o,provider="expired",expires="2021-01-01T00:00:00Z"),dict(o,provider="wrong",guests=3),
          dict(o,provider="no",available=False),dict(o,provider="search",url="https://example.org/search")]))
    assert [r["total"] for r in offers(plan)]==[800,1000]
