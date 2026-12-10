"""The curated destination list (60 cities from the organiser's catalogue) with interest
tags and real catalogue hotel rates, plus the destination recommendation tool."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

DATA_FILE = Path(__file__).resolve().parents[1] / "data" / "destinations.json"

INTERESTS = ("heritage", "culture", "spiritual", "nature", "mountains", "beaches", "adventure",
             "food", "shopping", "nightlife", "relaxation", "wildlife")


@lru_cache(maxsize=1)
def destinations() -> list[dict]:
    return json.loads(DATA_FILE.read_text(encoding="utf-8"))["destinations"]


def find_destination(name: str) -> dict | None:
    """A catalogue destination by its name, Wikipedia title or another name it goes by."""
    key = (name or "").strip().lower()
    if not key:
        return None
    for d in destinations():
        names = [d["name"], d["wikiTitle"], *d.get("aka", [])]
        if key in (n.lower() for n in names):
            return d
    return None


def destinations_in(region: str) -> list[dict]:
    """Catalogue destinations inside a state or country, e.g. "Kerala" or "Nepal"."""
    key = region.strip().lower()
    return [d for d in destinations() if key in (d["region"].lower(), d["country"].lower())]


def recommend_destinations(interests: list[str], exclude: list[str] | None = None,
                           limit: int = 6) -> list[dict]:
    """Rank destinations by how many of the traveller's interests they match."""
    wanted = {i.lower() for i in interests or []}
    skip = {e.lower() for e in exclude or []}
    scored = []
    for index, d in enumerate(destinations()):
        if d["name"].lower() in skip:
            continue
        matched = [t for t in d["tags"] if t in wanted]
        if wanted and not matched:
            continue
        scored.append((len(matched), -index, d, matched))
    scored.sort(key=lambda s: (s[0], s[1]), reverse=True)
    return [{"name": d["name"], "country": d["country"], "tags": d["tags"], "matched": matched}
            for _, _, d, matched in scored[:limit]]
