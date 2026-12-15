"""No persistent Google data. Route coordinates are lat, lon throughout."""
import math
import os
from typing import Literal, Annotated

import httpx
from pydantic import BaseModel, Field
from services import osm_service, routing_service
from utils.errors import ToolError, AppError

Point = tuple[Annotated[float, Field(ge=-90, le=90, strict=True)],
              Annotated[float, Field(ge=-180, le=180, strict=True)]]
Mode = Literal["DRIVE", "WALK", "BICYCLE", "TRANSIT"]


class Nearby(BaseModel):
    centre: Point
    query: str = Field(min_length=2, max_length=80)
    radius: int = Field(ge=1, le=50)


class RouteRequest(BaseModel):
    points: list[Point] = Field(min_length=2, max_length=27)
    mode: Mode
    google: bool = False


def waypoint(point):
    return {"location": {"latLng": {"latitude": point[0], "longitude": point[1]}}}


def google_request(method, payload, fields):
    key = os.getenv("GOOGLE_MAPS_API_KEY")
    if not key:
        raise ToolError("No server key")
    response = httpx.post("https://routes.googleapis.com/" + method, json=payload, timeout=7,
                          headers={"X-Goog-Api-Key": key, "X-Goog-FieldMask": fields})
    response.raise_for_status()
    return response.json()


def google_route(points, mode):
    if mode == "TRANSIT" and len(points) > 2:
        raise ToolError("Transit requires separate legs")
    payload = dict(origin=waypoint(points[0]), destination=waypoint(points[-1]), travelMode=mode,
                   polylineEncoding="GEO_JSON_LINESTRING", computeAlternativeRoutes=len(points)==2)
    if len(points)>2:
        payload["intermediates"] = list(map(waypoint, points[1:-1]))
    data = google_request("directions/v2:computeRoutes", payload,
                          "routes.distanceMeters,routes.duration,routes.polyline.geoJsonLinestring")
    return [dict(km=r["distanceMeters"]/1000, minutes=float(r["duration"].removesuffix("s"))/60,
                 geometry=[[lat,lon] for lon,lat in r["polyline"]["geoJsonLinestring"]["coordinates"]],
                 provider="Google Routes") for r in data["routes"]]


FAILURES = (ToolError, httpx.HTTPError, KeyError, TypeError, ValueError, IndexError, AttributeError)


def matrix_minutes(points, mode):
    """Only request adjacent travel estimates for a short planning shortlist."""
    if not os.getenv("GOOGLE_MAPS_API_KEY") or not 2 <= len(points) <= 7:
        return {}
    try:
        data = google_request("distanceMatrix/v2:computeRouteMatrix", {
            "origins":[{"waypoint":waypoint(p)} for p in points[:-1]],
            "destinations":[{"waypoint":waypoint(p)} for p in points[1:]], "travelMode":mode},
            "originIndex,destinationIndex,status,condition,duration")
        return {r["originIndex"]:math.ceil(float(r["duration"].removesuffix("s"))/60)
                for r in data if r.get("condition")=="ROUTE_EXISTS" and r["originIndex"]==r["destinationIndex"]}
    except FAILURES:
        return {}


def calculate(req):
    if req.google:
        try:
            routes = google_route(req.points,req.mode)
            if routes:
                return routes
        except FAILURES:
            pass
    if req.mode=="DRIVE":
        try:
            r = routing_service.route(req.points)
            return [dict(provider="OSRM", km=r["km"], geometry=r["geometry"],
                         minutes=sum(l["osrmMinutes"] for l in r["legs"]))]
        except FAILURES:
            pass
    return []


def nearby(req):
    lat, lon = req.centre
    try:
        return osm_service.search(req.query.strip(),lat,lon,
            box=min(1,req.radius/(110*max(.1,math.cos(math.radians(lat))))))
    except FAILURES:
        raise AppError("UNAVAILABLE","Nearby search unavailable. Try again later.",503)

