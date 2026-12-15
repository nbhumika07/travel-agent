"""Yatra: agentic AI travel planner (Flask).

Development:  python app.py           (http://127.0.0.1:5000)
Production:   gunicorn "app:create_app()" --workers 1 --threads 8 --timeout 120
              (one worker: planning jobs and their progress live in that process)
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
import os
import sys
from pathlib import Path

# Make `import services`, `import agents` ... work however the app is started.
APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from flask import Flask, jsonify, request  # noqa: E402
from pydantic import ValidationError  # noqa: E402
from werkzeug.exceptions import HTTPException  # noqa: E402

from config import settings  # noqa: E402
from database.db import Database  # noqa: E402
from services.job_service import JobRunner  # noqa: E402
from services.trip_service import TripService  # noqa: E402
from utils.errors import AppError  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__, instance_path=str(APP_DIR / "instance"))
    app.config.update(
        SECRET_KEY=settings.secret_key,
        MAPS_SERVER_ROUTES=bool(os.getenv("GOOGLE_MAPS_API_KEY")),
        MAPS_BROWSER_KEY=os.getenv("GOOGLE_MAPS_BROWSER_KEY", ""),
        DATABASE_PATH=settings.database_path,
        LEGACY_DATABASE_PATH=settings.legacy_database_path,
        JOBS_SYNCHRONOUS=False,
        EXTERNAL_WORKER=os.getenv("YATRA_EXTERNAL_WORKER") == "1",
        JSON_SORT_KEYS=False,
        MAX_CONTENT_LENGTH=64 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SEND_FILE_MAX_AGE_DEFAULT=7 * 24 * 3600,  # static files are versioned below, so cache them a week
    )
    if test_config:
        app.config.update(test_config)
    app.json.sort_keys = False

    db = Database(app.config["DATABASE_PATH"], app.config.get("LEGACY_DATABASE_PATH"))
    app.extensions["yatra"] = {
        "db": db,
        "trips": TripService(db),
        "jobs": JobRunner(db, synchronous=app.config["JOBS_SYNCHRONOUS"],
                          external=app.config["EXTERNAL_WORKER"] and not app.config["TESTING"]),
    }

    from routes.main_routes import bp as main_bp
    from routes.api_routes import bp as api_bp
    from routes.trip_routes import bp as trip_bp
    from routes.destination_routes import bp as destination_bp
    from routes.assistant_routes import bp as assistant_bp

    from routes.map_routes import bp as map_bp
    for blueprint in (map_bp, main_bp, api_bp, trip_bp, destination_bp, assistant_bp):
        app.register_blueprint(blueprint)

    if not app.testing:
        _limit_work(app)
    _register_error_handlers(app)
    _register_headers(app)
    _version_static_urls(app)
    return app


def _limit_work(app):
    """Bound expensive work for this single-user app. Leave SSE and polling alone."""
    lock = threading.Lock()
    recent = {}

    @app.before_request
    def check_work_limit():
        if request.method != "POST" or not request.path.startswith("/api/"):
            return None
        now = time.monotonic()
        with lock:
            if len(recent) >= 1024:
                for ip in list(recent):
                    if recent[ip][-1] <= now-60:
                        del recent[ip]
                if len(recent) >= 1024 and request.remote_addr not in recent:
                    raise AppError("RATE_LIMIT", "Please try again in a minute.",429)
            bucket = recent.setdefault(request.remote_addr,deque())
            while bucket and bucket[0] <= now-60:
                bucket.popleft()
            if len(bucket) >= 30:
                raise AppError("RATE_LIMIT","Too many requests. Please wait a minute.",429)
            bucket.append(now)


def _version_static_urls(app: Flask) -> None:
    """Add ?v=<file modified time> to static URLs: browsers cache files for a week, and a
    changed file gets a new URL, so nobody sees a stale script or stylesheet."""
    static_dir = Path(app.static_folder)

    @app.url_defaults
    def add_version(endpoint, values):
        if endpoint == "static" and "filename" in values and "v" not in values:
            try:
                values["v"] = int((static_dir / values["filename"]).stat().st_mtime)
            except OSError:
                pass


def _wants_json() -> bool:
    return request.path.startswith("/api/")


def _register_error_handlers(app: Flask) -> None:
    from flask import render_template

    @app.errorhandler(AppError)
    def app_error(exc: AppError):
        if _wants_json():
            return jsonify(error={"code": exc.code, "message": exc.message}), exc.status
        return render_template("error.html", status=exc.status, message=exc.message), exc.status

    @app.errorhandler(ValidationError)
    def validation_error(exc: ValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        field = ".".join(str(p) for p in first.get("loc", []))
        message = str(first.get("msg", "Invalid request")).removeprefix("Value error, ")
        return jsonify(error={"code": "VALIDATION", "message": f"{field}: {message}" if field else message}), 422

    @app.errorhandler(HTTPException)
    def http_error(exc: HTTPException):
        if _wants_json():
            return jsonify(error={"code": exc.name.upper().replace(" ", "_"), "message": exc.description}), exc.code
        message = "That page doesn't exist." if exc.code == 404 else exc.description
        return render_template("error.html", status=exc.code, message=message), exc.code

    @app.errorhandler(Exception)
    def unexpected(exc: Exception):
        logging.getLogger("yatra").exception("unhandled error")
        if _wants_json():
            return jsonify(error={"code": "INTERNAL", "message": "Something went wrong. Please try again."}), 500
        return render_template("error.html", status=500, message="Something went wrong. Please try again."), 500


def _register_headers(app: Flask) -> None:
    @app.after_request
    def security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    create_app().run(host="127.0.0.1", port=port, debug=settings.debug, threaded=True)
