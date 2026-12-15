from conftest import BASE_REQUEST, stream
from services.destination_resolver import resolve


def create(client):
    return stream(client.post("/api/trips", json=BASE_REQUEST))[1]["plan"]


def edit(client, p, action, **kw):
    result = stream(client.post(f"/api/trips/{p['id']}/edit",
                                json=dict(action=action, version=p["version"], **kw)))[1]
    assert result["type"] == "result", result
    return result["plan"]


def test_management(client):
    p = create(client)
    renamed = edit(client, p, "rename", value="Winter getaway")
    assert renamed["title"] == "Winter getaway"
    duplicate = edit(client, renamed, "duplicate")
    assert duplicate["id"] != p["id"] and duplicate["version"] == 1
    restored = edit(client, p, "restore")
    assert restored["version"] == 3 and restored["title"] == p["title"]
    assert restored["itinerary"] == p["itinerary"]
    stale = stream(client.post(f"/api/trips/{p['id']}/edit", json=dict(action="note",version=1,value="old")))[1]
    assert stale["type"] == "error"


def test_edit_schedule(client):
    p = create(client)
    visits = [i for i in p["itinerary"][1]["items"] if i["kind"] == "visit"]
    first = visits[0]["placeId"]
    changed = edit(client,p,"duration",key=first,minutes=45)
    assert changed["itinerary"][0] == p["itinerary"][0]
    assert any(i["durationMin"]==45 and i["placeId"]==first for i in changed["itinerary"][1]["items"])
    removed = edit(client,changed,"remove",key=first)
    assert not any(i["placeId"]==first for i in removed["itinerary"][1]["items"])
    assert removed["budget"]["total"] == sum(c["amount"] for c in removed["budget"]["categories"])
    added = edit(client,removed,"add",key=first,day=2)
    assert any(i["placeId"]==first for i in added["itinerary"][1]["items"])
    assert client.get(f"/trips/{p['id']}").status_code==200


def test_context_and_confirmation(client):
    p = create(client)
    def chat(message):
        return stream(client.post("/api/assistant", json=dict(planId=p["id"],version=1,
                      conversationId="context",message=message)))[1]
    assert "Day 2" in chat("Show me day two")["reply"]
    assert p["local"]["stays"][0]["name"] in chat("Compare hotels")["reply"]
    assert p["local"]["stays"][1]["name"] in chat("Tell me about the second hotel")["reply"]
    assert chat("Use that hotel")["confirmation"]
    assert "unchanged" in chat("Cancel")["reply"]
    visit = next(i for i in p["itinerary"][1]["items"] if i["kind"]=="visit")
    assert chat("Remove "+visit["title"])["confirmation"]
    assert client.get("/api/trips/"+p["id"]).get_json()["version"]==1
    result = chat("Confirm")
    assert result["version"]==2
    assert result["plan"]["itinerary"][0] == p["itinerary"][0]
    assert "pending" in chat("Confirm")["reply"]


def test_preview_and_directions(client):
    p = create(client)
    result = client.post("/api/trips/"+p["id"]+"/estimate",
                         json=dict(version=1,travellers=4,style="luxury"))
    assert result.status_code==200 and result.json["rooms"]==2
    from services.budget_service import daily_estimates
    assert sum(daily_estimates(p)) == p["budget"]["total"]
    daily = stream(client.post("/api/assistant",json={"planId":p["id"],"message":"How much for day two?"}))[1]
    assert f"{daily_estimates(p)[1]:,}" in daily["reply"]
    assert result.json["total"] > p["budget"]["total"]
    first = next(i for d in p["itinerary"] for i in d["items"] if i["kind"]=="visit")
    reply = stream(client.post("/api/assistant", json={"planId":p["id"],
                   "message":f"How far is {first['title']} from my suggested hotel?"}))[1]["reply"]
    assert "Directions" in reply and "km" in reply
    assert client.get("/api/trips/"+p["id"]).json["version"]==1


def test_queue_restart(app, client):
    from services.job_service import JobRunner
    from worker import consume_one
    ext = app.extensions["yatra"]
    db = ext["db"]
    ext["jobs"] = JobRunner(db, external=True)
    status = client.post("/api/trips",json=BASE_REQUEST).get_json()
    assert status["status"] == "queued"
    db.interrupt_unfinished_jobs(preserve_queue=True)
    assert consume_one(db,ext["trips"])
    assert not consume_one(db,ext["trips"])
    assert client.get(status["statusUrl"]).get_json()["status"]=="completed"
    assert "event: result" in client.get(status["eventsUrl"]).get_data(as_text=True)


def test_nearby(client):
    rows = client.get("/api/destinations?q=weekend+destinations+near+Mumbai").get_json()["destinations"]
    assert rows and rows[0]["name"] != "Mumbai"
    distances = [r["nearbyKm"] for r in rows]
    assert distances==sorted(distances)


def test_activity_and_stay(client):
    p = create(client)
    a = next(r for r in p["recommendations"] if r["type"]=="activity")
    saved = edit(client,p,"optional",key=a["placeId"])
    assert a["placeId"] in saved["optionalPlaces"]
    stay = saved["local"]["stays"][1]
    changed = edit(client,saved,"stay",key=stay["id"])
    assert changed["local"]["stays"][0]["id"] == stay["id"]
    assert changed["itinerary"][-1]["items"][-1]["time"] <= p["itinerary"][-1]["items"][-1]["time"]
    first = next(i for i in changed["itinerary"][1]["items"] if i["kind"]=="visit")
    swapped = edit(client,changed,"replace",key=first["placeId"],value=a["placeId"])
    assert any(i["title"]==a["title"] for i in swapped["itinerary"][1]["items"])


def test_discovery_context(client):
    def send(message):
        return stream(client.post("/api/assistant", json={"conversationId":"newtrip","message":message}))[1]
    assert "Jaipur" in send("I want to visit Jaipur")["reply"]
    assert send("Mostly history and food")["intent"]=="question"
    created = send("Plan it for 3 days")
    assert created["plan"]["destination"]["name"]=="Jaipur"
    assert created["plan"]["days"]==3


def test_region_clarification():
    assert resolve("NCR",network=False)["status"]=="region"
