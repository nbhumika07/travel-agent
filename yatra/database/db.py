"""SQLite storage for trips (with versions), favourites, preferences and chat history.

* The database file and its folder are created on first start; migrations in
  database/migrations run in order and are recorded with PRAGMA user_version.
* Every write runs in a transaction. Saving a version never replaces an existing one.
* Trips saved by the previous version of Yatra (backend/data/yatra.db) are imported once.
* If the file cannot be opened, an in-memory SQLite database is used so the app still
  starts, and /api/health says so.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from utils.clock import now_iso

logger = logging.getLogger("yatra.db")
MIGRATIONS = Path(__file__).resolve().parent / "migrations"


class VersionExists(Exception):
    """A plan version with this number is already saved for the trip."""


class Database:
    def __init__(self, path: str, legacy_path: str | None = None):
        self.path = path
        self.mode = "sqlite"
        self.note: str | None = None
        self._lock = threading.RLock()
        self._shared: sqlite3.Connection | None = None
        try:
            folder = os.path.dirname(os.path.abspath(path))
            os.makedirs(folder, exist_ok=True)
            with self.connect() as conn:
                self._migrate(conn)
        except (OSError, sqlite3.Error) as exc:
            logger.warning("SQLite file unavailable (%s); using an in-memory database", exc)
            self.mode = "memory"
            self.note = f"The database file could not be opened ({exc}); trips are kept until the server stops."
            self._shared = sqlite3.connect(":memory:", check_same_thread=False)
            self._shared.row_factory = sqlite3.Row
            self._shared.execute("PRAGMA foreign_keys = ON")
            with self.connect() as conn:
                self._migrate(conn)
        if legacy_path and self.mode == "sqlite":
            self._import_legacy(legacy_path)

    # ---- connections and migrations ----------------------------------------------------

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """A connection inside a transaction: committed on success, rolled back on error."""
        with self._lock:
            if self._shared is not None:
                conn = self._shared
            else:
                conn = sqlite3.connect(self.path, timeout=10)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys = ON")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                if self._shared is None:
                    conn.close()

    def _migrate(self, conn: sqlite3.Connection) -> None:
        current = conn.execute("PRAGMA user_version").fetchone()[0]
        for script in sorted(MIGRATIONS.glob("*.sql")):
            number = int(script.name.split("_", 1)[0])
            if number > current:
                conn.executescript(script.read_text(encoding="utf-8"))
                conn.execute(f"PRAGMA user_version = {number}")
                logger.info("applied migration %s", script.name)

    def schema_version(self) -> int:
        with self.connect() as conn:
            return conn.execute("PRAGMA user_version").fetchone()[0]

    # ---- trips and versions ------------------------------------------------------------

    def save_version(self, plan: dict) -> None:
        """Store a new plan version (and create or update the trip row) in one transaction."""
        body = json.dumps(plan, ensure_ascii=False)
        destination = plan["destination"]
        history = plan.get("history") or [{}]
        with self.connect() as conn:
            exists = conn.execute("SELECT 1 FROM trip_versions WHERE trip_id = ? AND version = ?",
                                  (plan["id"], plan["version"])).fetchone()
            if exists:
                raise VersionExists(f"trip {plan['id']} already has version {plan['version']}")
            conn.execute(
                """INSERT INTO trips (id, title, destination, country, image, start_date, end_date, days, travellers,
                                      status, current_version, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET title = excluded.title, destination = excluded.destination,
                       country = excluded.country, image = excluded.image, start_date = excluded.start_date,
                       end_date = excluded.end_date, days = excluded.days, travellers = excluded.travellers,
                       status = excluded.status, current_version = excluded.current_version,
                       updated_at = excluded.updated_at""",
                (plan["id"], plan["title"], destination["name"], destination.get("country", ""),
                 destination.get("image"), plan.get("startDate"), plan.get("endDate"), plan["days"],
                 plan["travellers"], plan["status"], plan["version"], plan["createdAt"], plan["updatedAt"]),
            )
            conn.execute(
                """INSERT INTO trip_versions (trip_id, version, created_at, instruction, total, currency, plan_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (plan["id"], plan["version"], plan["updatedAt"], history[-1].get("instruction") or "Created",
                 plan["budget"]["total"], plan["budget"]["currency"], body),
            )
            self._write_details(conn, plan)

    def _write_details(self, conn: sqlite3.Connection, plan: dict) -> None:
        key = (plan["id"], plan["version"])
        for table in ("itinerary_items", "itinerary_days", "budget_items", "accommodations", "restaurants"):
            conn.execute(f"DELETE FROM {table} WHERE trip_id = ? AND version = ?", key)
        for day in plan["itinerary"]:
            conn.execute(
                "INSERT INTO itinerary_days (trip_id, version, day, date, title, weather, km) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (*key, day["day"], day.get("date"), day["title"], (day.get("weather") or {}).get("summary"), day["km"]),
            )
            for position, item in enumerate(day["items"]):
                conn.execute(
                    """INSERT INTO itinerary_items (trip_id, version, day, position, kind, start_time, end_time, title,
                                                    place_id, category, lat, lon, duration_min, travel_min, travel_km, cost)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (*key, day["day"], position, item["kind"], item["time"], item["endTime"], item["title"],
                     item.get("placeId"), item.get("category"), item.get("lat"), item.get("lon"),
                     item["durationMin"], item.get("travelMin", 0), item.get("travelKm", 0), item.get("cost", 0)),
                )
        for line in plan["budget"]["categories"]:
            conn.execute(
                "INSERT INTO budget_items (trip_id, version, key, label, amount, source, basis) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (*key, line["key"], line["label"], line["amount"], line["source"], line["basis"]),
            )
        self._write_local(conn, key, plan.get("local"))

    def _write_local(self, conn: sqlite3.Connection, key: tuple, local: dict | None) -> None:
        if not local:
            return
        for stay in local.get("stays", []):
            conn.execute(
                """INSERT OR IGNORE INTO accommodations (trip_id, version, osm_id, name, type_label, stars, distance_km,
                                                         website, lat, lon) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (*key, stay["id"], stay["name"], stay["typeLabel"], stay.get("stars"), stay.get("distanceKm"),
                 stay.get("website"), stay["lat"], stay["lon"]),
            )
        for day, places in (local.get("food") or {}).items():
            for place in places:
                conn.execute(
                    """INSERT OR IGNORE INTO restaurants (trip_id, version, day, osm_id, name, type_label, cuisine,
                                                          vegetarian, distance_km, lat, lon)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (*key, int(day), place["id"], place["name"], place["typeLabel"], ", ".join(place.get("cuisine", [])),
                     place.get("vegetarian"), place.get("distanceKm"), place["lat"], place["lon"]),
                )

    def update_version(self, plan: dict) -> None:
        """Change details of an existing version (its status, or places to stay and eat added
        later). The version number stays the same; nothing else is replaced."""
        with self.connect() as conn:
            updated = conn.execute("UPDATE trip_versions SET plan_json = ? WHERE trip_id = ? AND version = ?",
                                   (json.dumps(plan, ensure_ascii=False), plan["id"], plan["version"])).rowcount
            if not updated:
                raise KeyError(f"trip {plan['id']} has no version {plan['version']}")
            current = conn.execute("SELECT current_version FROM trips WHERE id = ?", (plan["id"],)).fetchone()
            if current and current[0] == plan["version"]:
                conn.execute("UPDATE trips SET status = ?, updated_at = ? WHERE id = ?",
                             (plan["status"], now_iso(), plan["id"]))
            key = (plan["id"], plan["version"])
            conn.execute("DELETE FROM accommodations WHERE trip_id = ? AND version = ?", key)
            conn.execute("DELETE FROM restaurants WHERE trip_id = ? AND version = ?", key)
            self._write_local(conn, key, plan.get("local"))

    def get_plan(self, trip_id: str, version: int | None = None) -> dict | None:
        with self.connect() as conn:
            if version is None:
                row = conn.execute(
                    """SELECT v.plan_json FROM trip_versions v JOIN trips t ON t.id = v.trip_id
                       WHERE v.trip_id = ? AND v.version = t.current_version""", (trip_id,)).fetchone()
            else:
                row = conn.execute("SELECT plan_json FROM trip_versions WHERE trip_id = ? AND version = ?",
                                   (trip_id, version)).fetchone()
        return json.loads(row["plan_json"]) if row else None

    def list_trips(self) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                """SELECT t.*, v.total, v.currency FROM trips t
                   JOIN trip_versions v ON v.trip_id = t.id AND v.version = t.current_version
                   ORDER BY t.updated_at DESC""").fetchall()
        return [dict(r) for r in rows]

    def list_versions(self, trip_id: str) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                """SELECT version, created_at, instruction, total, currency FROM trip_versions
                   WHERE trip_id = ? ORDER BY version""", (trip_id,)).fetchall()
        return [dict(r) for r in rows]

    def delete_trip(self, trip_id: str) -> bool:
        with self.connect() as conn:
            return conn.execute("DELETE FROM trips WHERE id = ?", (trip_id,)).rowcount > 0

    def count_rows(self, table: str, trip_id: str, version: int) -> int:
        """For checks and tests: rows of one version in a detail table."""
        allowed = {"itinerary_days", "itinerary_items", "budget_items", "accommodations", "restaurants"}
        if table not in allowed:
            raise ValueError(table)
        with self.connect() as conn:
            return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE trip_id = ? AND version = ?",
                                (trip_id, version)).fetchone()[0]

    # ---- favourites, preferences, chat --------------------------------------------------

    def list_favorites(self) -> list[str]:
        with self.connect() as conn:
            return [r["name"] for r in conn.execute("SELECT name FROM favorites ORDER BY created_at, name")]

    def set_favorite(self, name: str, on: bool) -> None:
        with self.connect() as conn:
            if on:
                conn.execute("INSERT OR IGNORE INTO favorites (name, created_at) VALUES (?, ?)", (name, now_iso()))
            else:
                conn.execute("DELETE FROM favorites WHERE name = ?", (name,))

    def get_preferences(self) -> dict:
        with self.connect() as conn:
            row = conn.execute("SELECT body FROM preferences WHERE id = 1").fetchone()
        return json.loads(row["body"]) if row else {}

    def set_preferences(self, prefs: dict) -> None:
        with self.connect() as conn:
            conn.execute("INSERT INTO preferences (id, body) VALUES (1, ?) "
                         "ON CONFLICT(id) DO UPDATE SET body = excluded.body", (json.dumps(prefs),))

    def add_message(self, conversation_id: str, role: str, content: str, extra: dict | None = None) -> None:
        with self.connect() as conn:
            conn.execute("INSERT INTO chat_messages (conversation_id, role, content, extra, created_at) "
                         "VALUES (?, ?, ?, ?, ?)", (conversation_id, role, content, json.dumps(extra or {}), now_iso()))

    def get_messages(self, conversation_id: str, limit: int = 50) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT role, content, extra, created_at FROM chat_messages WHERE conversation_id = ? "
                                "ORDER BY id DESC LIMIT ?", (conversation_id, limit)).fetchall()
        return [{"role": r["role"], "content": r["content"], "extra": json.loads(r["extra"]),
                 "createdAt": r["created_at"]} for r in reversed(rows)]

    # ---- background jobs ---------------------------------------------------------------

    def create_job(self, job_id: str, kind: str, trip_id: str | None, payload: dict) -> None:
        now = now_iso()
        with self.connect() as conn:
            conn.execute("INSERT INTO jobs (id, kind, status, trip_id, payload, created_at, updated_at) "
                         "VALUES (?, ?, 'queued', ?, ?, ?, ?)",
                         (job_id, kind, trip_id, json.dumps(payload, default=str), now, now))

    def add_job_event(self, job_id: str, seq: int, event: dict) -> None:
        with self.connect() as conn:
            conn.execute("INSERT OR IGNORE INTO job_events (job_id, seq, type, body) VALUES (?, ?, ?, ?)",
                         (job_id, seq, event["type"], json.dumps(event, ensure_ascii=False, default=str)))

    def update_job(self, job_id: str, *, status: str | None = None, result: dict | None = None,
                   error: dict | None = None, cancel_requested: bool | None = None) -> None:
        sets, values = ["updated_at = ?"], [now_iso()]
        if status is not None:
            sets.append("status = ?")
            values.append(status)
        if result is not None:
            sets.append("result = ?")
            values.append(json.dumps(result, ensure_ascii=False, default=str))
        if error is not None:
            sets.append("error = ?")
            values.append(json.dumps(error, ensure_ascii=False))
        if cancel_requested is not None:
            sets.append("cancel_requested = ?")
            values.append(int(cancel_requested))
        with self.connect() as conn:
            conn.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id = ?", (*values, job_id))

    def get_job(self, job_id: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            events = [json.loads(r["body"]) for r in conn.execute(
                "SELECT body FROM job_events WHERE job_id = ? ORDER BY seq", (job_id,))]
        job = dict(row)
        for key in ("payload", "result", "error"):
            job[key] = json.loads(job[key]) if job[key] else None
        job["events"] = events
        return job

    def claim_job(self):
        """Serialize the claim, then release the database before doing network I/O."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT id FROM jobs WHERE status='queued' AND cancel_requested=0 "
                               "ORDER BY created_at, rowid LIMIT 1").fetchone()
            if row:
                conn.execute("UPDATE jobs SET status='running',updated_at=? WHERE id=?", (now_iso(), row["id"]))
                return row["id"]
        return None

    def cancellation_requested(self, job_id):
        with self.connect() as conn:
            row = conn.execute("SELECT cancel_requested FROM jobs WHERE id=?", (job_id,)).fetchone()
            return bool(row and row[0])

    def interrupt_unfinished_jobs(self, preserve_queue=False) -> int:
        """Jobs that were queued or running when the server stopped can't continue: mark them
        failed (with an error event, so a waiting page stops waiting) and let them be retried."""
        error = {"code": "INTERRUPTED", "message": "The server restarted before this finished. Try again."}
        with self.connect() as conn:
            rows = conn.execute("SELECT id FROM jobs WHERE status IN ('running','revising') "
                                "OR (status='queued' AND ?=0)", (int(preserve_queue),)).fetchall()
            for row in rows:
                seq = conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM job_events WHERE job_id = ?",
                                   (row["id"],)).fetchone()[0]
                conn.execute("INSERT INTO job_events (job_id, seq, type, body) VALUES (?, ?, 'error', ?)",
                             (row["id"], seq, json.dumps({"id": seq, "type": "error", **error})))
                conn.execute("UPDATE jobs SET status = 'failed', error = ?, updated_at = ? WHERE id = ?",
                             (json.dumps(error), now_iso(), row["id"]))
            conn.execute("DELETE FROM jobs WHERE status IN ('completed','failed','cancelled','waiting_input') AND updated_at < strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-14 days')")
        return len(rows)

    # ---- sharing -------------------------------------------------------------------------

    def set_share_token(self, trip_id: str, token: str | None) -> bool:
        with self.connect() as conn:
            return conn.execute("UPDATE trips SET share_token = ? WHERE id = ?", (token, trip_id)).rowcount > 0

    def get_share_token(self, trip_id: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT share_token FROM trips WHERE id = ?", (trip_id,)).fetchone()
        return row["share_token"] if row else None

    def trip_for_share_token(self, token: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT id FROM trips WHERE share_token = ?", (token,)).fetchone()
        return row["id"] if row else None

    # ---- image details cache ---------------------------------------------------------------

    def cached_images(self, titles: list[str], max_age_days: int = 14) -> dict[str, dict | None]:
        if not titles:
            return {}
        marks = ",".join("?" * len(titles))
        with self.connect() as conn:
            rows = conn.execute(f"SELECT title, body FROM image_cache WHERE title IN ({marks}) "
                                f"AND fetched_at >= datetime('now', ?)", (*titles, f"-{max_age_days} days")).fetchall()
        return {r["title"]: json.loads(r["body"]) for r in rows}

    def cache_images(self, cards: dict[str, dict | None]) -> None:
        with self.connect() as conn:
            conn.executemany("INSERT INTO image_cache (title, body, fetched_at) VALUES (?, ?, datetime('now')) "
                             "ON CONFLICT(title) DO UPDATE SET body = excluded.body, fetched_at = excluded.fetched_at",
                             [(t, json.dumps(c)) for t, c in cards.items()])

    # ---- one-time import from the previous Yatra (FastAPI) database ---------------------

    def _import_legacy(self, legacy_path: str) -> None:
        if not os.path.exists(legacy_path) or os.path.abspath(legacy_path) == os.path.abspath(self.path):
            return
        with self.connect() as conn:
            if conn.execute("SELECT 1 FROM app_meta WHERE key = 'legacy_imported'").fetchone():
                return
        imported = 0
        try:
            source = sqlite3.connect(f"{Path(legacy_path).resolve().as_uri()}?mode=ro", uri=True)
            source.row_factory = sqlite3.Row
            tables = {r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            plans = [json.loads(r["body"]) for r in source.execute("SELECT body FROM plans")] if "plans" in tables else []
            favorites = [r["name"] for r in source.execute("SELECT name FROM favorites")] if "favorites" in tables else []
            source.close()
        except sqlite3.Error as exc:
            logger.warning("could not read the old database %s: %s", legacy_path, exc)
            return
        for plan in plans:
            try:
                self.save_version(plan)
                imported += 1
            except (VersionExists, KeyError, TypeError, sqlite3.Error) as exc:
                logger.warning("skipped an old trip during import: %s", exc)
        for name in favorites:
            self.set_favorite(name, True)
        with self.connect() as conn:
            conn.execute("INSERT INTO app_meta (key, value) VALUES ('legacy_imported', ?)",
                         (f"{imported} trips from {legacy_path} at {now_iso()}",))
        logger.info("imported %d trips from the previous Yatra database", imported)
