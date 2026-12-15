from flask import Blueprint, jsonify
from routes.common import body
from services import map_service as maps

bp = Blueprint("maps", __name__, url_prefix="/api/maps")


@bp.post("/route")
def route():
    response = jsonify(routes=maps.calculate(body(maps.RouteRequest)))
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.post("/nearby")
def nearby():
    return {"items":maps.nearby(body(maps.Nearby))}

