"""Road distances between a day's stops (OSRM, OpenStreetMap routing).

Uses the public OSRM demo server, which allows light, non-commercial use: Yatra sends at
most one request per planned day and caches every answer. When it does not answer, the
caller falls back to straight-line distances and labels them as approximate.

OSRM's driving times assume free-flowing traffic, so Yatra keeps its own city-speed
estimate for travel time and uses OSRM only for the road distance and the route shape.
"""
from __future__ import annotations

import threading

from services.http_client import get_json
from utils.errors import ToolError

OSRM_URL = "https://router.project-osrm.org/route/v1/driving/"
SOURCE = "OSRM road route (OpenStreetMap data)"
_cache: dict[str, dict] = {}
_lock = threading.Lock()


def _key(points: list[tuple[float, float]]) -> str:
    return ";".join(f"{lon:.5f},{lat:.5f}" for lat, lon in points)


def route(points: list[tuple[float, float]]) -> dict:
    """Road route through `points` (lat, lon) in order.

    Returns {"legs": [{"km": float, "osrmMinutes": float}, ...], "geometry": [[lat, lon], ...],
    "km": float, "source": str}. Raises ToolError when the service fails.
    """
    if len(points) < 2:
        return {"legs": [], "geometry": [list(p) for p in points], "km": 0.0, "source": SOURCE}
    key = _key(points)
    with _lock:
        if key in _cache:
            return _cache[key]
    data = get_json(OSRM_URL + key, {"overview": "full", "geometries": "geojson", "steps": "false"},
                    attempts=1, timeout=8)
    if not isinstance(data,dict):
        raise ToolError("Unexpected route response")
    if data.get("code") != "Ok" or not data.get("routes"):
        raise ToolError(f"OSRM could not route these stops ({(data or {}).get('code', 'no answer')})")
    try:
        return _validated_route(data,points,key)
    except (KeyError, TypeError, AttributeError, ValueError, IndexError) as exc:
        raise ToolError("Invalid road route data") from exc


def _validated_route(data,points,key):
    best = data["routes"][0]
    legs = best.get("legs") or []
    if len(legs) != len(points) - 1:
        raise ToolError("OSRM answered with the wrong number of route legs")
    result = {
        "legs": [{"km": round(leg["distance"] / 1000, 1), "osrmMinutes": round(leg["duration"] / 60, 1)}
                 for leg in legs],
        "geometry": [[round(lat, 5), round(lon, 5)] for lon, lat in best["geometry"]["coordinates"]],
        "km": round(best["distance"] / 1000, 1),
        "source": SOURCE,
    }
    with _lock:
        if len(_cache) >= 256:
            _cache.pop(next(iter(_cache)))
        _cache[key] = result
    return result


def clear_cache() -> None:
    with _lock:
        _cache.clear()
