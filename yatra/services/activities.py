"""Prepare real OSM discoveries for the same editor as Wikipedia sights."""
from services.wikipedia_service import ENTRY_FEE_INR, VISIT_MINUTES
from utils.geo_math import distance_km

IDEAS = {
    "museum": ("museum", "Explore the collections at your own pace"),
    "gallery": ("museum", "Take a self-guided gallery tour"),
    "market": ("market", "Browse stalls and local products"),
    "viewpoint": ("nature", "Take a photography break"),
    "park": ("garden", "Take a walk through the park"),
    "garden": ("garden", "Take a garden walk"),
    "beach": ("beach", "Walk along the shore"),
    "lake": ("nature", "Stop for lakeside views"),
}


def enrich(plan):
    dest = plan["destination"]
    places = plan["_research"].setdefault("attractions", [])
    known = {p["id"] for p in places}
    for r in plan["recommendations"]:
        if r["type"]!="activity" or not r.get("placeId") or r["placeId"] in known:
            continue
        kind = r["detail"].split(" · ")[0].lower()
        category, idea = next((v for k,v in IDEAS.items() if k in kind), ("landmark","Explore the site independently"))
        places.append(dict(id=r["placeId"],name=r["title"],category=category,description=idea,
                           image=None,url=r["url"],lat=r["lat"],lon=r["lon"],openingHours=r["openingHours"],
                           distanceKm=round(distance_km(dest["lat"],dest["lon"],r["lat"],r["lon"]),1),
                           indoor=category=="museum",visitMinutes=VISIT_MINUTES[category],
                           entryFeeInr=ENTRY_FEE_INR[category],feeTag=r.get("feeTag"),
                           matchesInterests=False, score=0.1, source=r["source"], optionalActivity=True))
