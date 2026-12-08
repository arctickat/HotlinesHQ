"""
AutoInventoryAI (AIAI) IMS Connectivity Monitor

Slowly and sequentially checks Blender IMS connectivity once per hour across
active AIAI yards (from aiai.ai_settings and recent aiai.ai_parts_log in the
avai PostgreSQL database).

Connectivity rule (mirrors autoinventory index.php get_ims_connectivity /
functions.php blenderget_retry):
  - GET https://www.hotlinesng.com/blender.php?alias=<ALIAS>&route=<ROUTE>
  - Header: Authorization: Basic <BLENDER_API_AUTH>
  - Routes:
      Pinnacle / Pinnacle Pro -> getpinnaclelookups
      Powerlink               -> getvehiclelookups
      Checkmate               -> getcheckmatecapabilities
  - 5s connect timeout, 15s total timeout; try twice, 1 second apart.
  - Connected iff HTTP 200 AND body is a non-empty JSON object/array AND
    has no "error" key.
  - Mark DOWN only after 2 consecutive hourly failures; mark UP on first good check.
"""

from __future__ import annotations

import json
import os
import random
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any

import psycopg2
import psycopg2.extras
import requests
from dotenv import load_dotenv

BLENDER_URL = "https://www.hotlinesng.com/blender.php"
CONNECT_TIMEOUT_SECS = 5
TOTAL_TIMEOUT_SECS = 15
RETRY_DELAY_SECS = 1
CYCLE_SECONDS = 3600

ROUTE_BY_IMS = {
    "PINNACLE": "getpinnaclelookups",
    "PINNACLE PRO": "getpinnaclelookups",
    "POWERLINK": "getvehiclelookups",
    "CHECKMATE": "getcheckmatecapabilities",
}

AIAI_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS aiai_ims_yard_status (
    alias                TEXT PRIMARY KEY,
    account_name         TEXT,
    ims_name             TEXT NOT NULL,
    route                TEXT NOT NULL,
    status               TEXT NOT NULL DEFAULT 'UNKNOWN',
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_check_ok        INTEGER,
    last_checked_at      TEXT,
    last_ok_at           TEXT,
    last_fail_at         TEXT,
    down_since           TEXT,
    last_http_status     INTEGER,
    last_error           TEXT,
    last_latency_ms      INTEGER,
    last_attempts        INTEGER
);

CREATE TABLE IF NOT EXISTS aiai_ims_monitor_state (
    id                INTEGER PRIMARY KEY CHECK (id = 1),
    cycle_started_at  TEXT,
    cycle_finished_at TEXT,
    total_yards       INTEGER NOT NULL DEFAULT 0,
    checked_in_cycle  INTEGER NOT NULL DEFAULT 0,
    interval_seconds  REAL NOT NULL DEFAULT 0,
    current_alias     TEXT,
    last_cycle_error  TEXT,
    updated_at        TEXT
);

CREATE TABLE IF NOT EXISTS aiai_ims_check_history (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    alias                TEXT NOT NULL,
    checked_at           TEXT NOT NULL,
    ok                   INTEGER NOT NULL,
    http_status          INTEGER,
    error                TEXT,
    latency_ms           INTEGER,
    attempts             INTEGER,
    status_after         TEXT NOT NULL,
    consecutive_failures INTEGER NOT NULL
);
"""

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_ENV_PATH = os.path.join(_BASE_DIR, ".env")

_monitor_lock = threading.Lock()
_monitor_started = False
_stop_event = threading.Event()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_blender_route(ims_name: str | None) -> str | None:
    norm = (ims_name or "").strip().upper()
    if norm in ROUTE_BY_IMS:
        return ROUTE_BY_IMS[norm]
    if norm.startswith("PINNACLE"):
        return "getpinnaclelookups"
    return None


def get_blender_auth_header() -> str | None:
    load_dotenv(_ENV_PATH, override=True)
    raw = (os.getenv("BLENDER_API_AUTH") or "").strip()
    if not raw:
        return None
    if raw.lower().startswith("basic "):
        token = raw[6:].strip()
        return f"Basic {token}" if token else None
    return f"Basic {raw}"


def ensure_aiai_tables(db_path: str) -> None:
    conn = sqlite3.connect(db_path, timeout=15)
    try:
        conn.executescript(AIAI_SCHEMA_SQL)
        conn.execute(
            "INSERT OR IGNORE INTO aiai_ims_monitor_state (id, total_yards, checked_in_cycle, interval_seconds) VALUES (1, 0, 0, 0)"
        )
        conn.commit()
    finally:
        conn.close()


def fetch_aiai_yards() -> list[dict[str, str]]:
    """
    Query avai PostgreSQL for active AutoInventoryAI yards and their IMS system.
    Read-only query only.
    """
    load_dotenv(_ENV_PATH, override=True)
    conn = psycopg2.connect(
        host=os.getenv("PG_HOST"),
        port=int(os.getenv("PG_PORT", 5432)),
        dbname=os.getenv("AVAI_PG_DATABASE", "avai"),
        user=os.getenv("PG_USER"),
        password=os.getenv("PG_PASSWORD"),
        connect_timeout=10,
    )
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(
            """
            WITH aiai_yards AS (
                SELECT UPPER(TRIM(alias)) AS alias
                FROM aiai.ai_settings
                WHERE COALESCE(yard_enabled, 1) = 1
                UNION
                SELECT UPPER(TRIM(alias)) AS alias
                FROM aiai.ai_parts_log
                WHERE created_at >= NOW() - INTERVAL '30 days'
            )
            SELECT y.alias,
                   COALESCE(NULLIF(TRIM(a.account_name), ''), y.alias) AS account_name,
                   UPPER(TRIM(COALESCE(a.ims_name, ''))) AS ims_name
            FROM aiai_yards y
            JOIN public.accounts a
              ON UPPER(TRIM(a.alias)) = y.alias
            WHERE UPPER(TRIM(COALESCE(a.ims_name, ''))) IN (
                'PINNACLE', 'PINNACLE PRO', 'POWERLINK', 'CHECKMATE'
            )
            ORDER BY y.alias;
            """
        )
        rows = cur.fetchall()
        cur.close()
    finally:
        conn.close()

    yards: list[dict[str, str]] = []
    for r in rows:
        route = get_blender_route(r["ims_name"])
        if not route:
            continue
        yards.append(
            {
                "alias": r["alias"],
                "account_name": r["account_name"],
                "ims_name": r["ims_name"],
                "route": route,
            }
        )
    return yards


def evaluate_blender_response(status_code: int, body_text: str) -> tuple[bool, str | None]:
    """
    Connected = HTTP 200 AND body is a non-empty JSON array/object AND no "error" key.
    """
    if status_code != 200:
        return False, f"HTTP {status_code}"

    try:
        data = json.loads(body_text)
    except ValueError:
        return False, "Invalid JSON response"

    if not isinstance(data, (dict, list)) or len(data) == 0:
        return False, "Empty or invalid JSON payload"

    if isinstance(data, dict) and "error" in data:
        err_val = data.get("error")
        if err_val:
            return False, f"API error: {str(err_val)[:200]}"
        return False, "Response contained error key"

    return True, None


def check_blender_once(alias: str, route: str, auth_header: str) -> dict[str, Any]:
    """Perform a single read-only GET to blender.php with 5s connect / 15s total timeout."""
    started = time.monotonic()
    resp = None
    try:
        resp = requests.get(
            BLENDER_URL,
            params={"alias": alias, "route": route},
            headers={"Authorization": auth_header},
            timeout=(CONNECT_TIMEOUT_SECS, TOTAL_TIMEOUT_SECS),
            stream=True,
        )
        chunks: list[bytes] = []
        for chunk in resp.iter_content(chunk_size=16384):
            if time.monotonic() - started > TOTAL_TIMEOUT_SECS:
                raise requests.exceptions.Timeout(
                    f"Total timeout ({TOTAL_TIMEOUT_SECS}s) exceeded"
                )
            if chunk:
                chunks.append(chunk)

        if time.monotonic() - started > TOTAL_TIMEOUT_SECS:
            raise requests.exceptions.Timeout(
                f"Total timeout ({TOTAL_TIMEOUT_SECS}s) exceeded"
            )

        body_text = b"".join(chunks).decode(resp.encoding or "utf-8", errors="replace")
        latency_ms = int((time.monotonic() - started) * 1000)
        ok, err = evaluate_blender_response(resp.status_code, body_text)
        return {
            "ok": ok,
            "http_status": resp.status_code,
            "error": err,
            "latency_ms": latency_ms,
        }
    except requests.exceptions.RequestException as exc:
        latency_ms = int((time.monotonic() - started) * 1000)
        return {
            "ok": False,
            "http_status": getattr(resp, "status_code", None),
            "error": str(exc)[:240],
            "latency_ms": latency_ms,
        }
    finally:
        if resp is not None:
            resp.close()


def check_yard_connectivity(
    alias: str,
    route: str,
    auth_header: str,
    check_fn=check_blender_once,
    sleep_fn=time.sleep,
) -> dict[str, Any]:
    """Try twice, 1 second apart. Returns connected on first success."""
    first = check_fn(alias, route, auth_header)
    if first["ok"]:
        return {**first, "attempts": 1}

    sleep_fn(RETRY_DELAY_SECS)
    second = check_fn(alias, route, auth_header)
    return {**second, "attempts": 2}


def sync_yards_to_db(conn: sqlite3.Connection, yards: list[dict[str, str]]) -> None:
    active_aliases = [y["alias"] for y in yards]
    for y in yards:
        conn.execute(
            """
            INSERT INTO aiai_ims_yard_status (alias, account_name, ims_name, route, status, consecutive_failures)
            VALUES (?, ?, ?, ?, 'UNKNOWN', 0)
            ON CONFLICT(alias) DO UPDATE SET
                account_name = excluded.account_name,
                ims_name     = excluded.ims_name,
                route        = excluded.route
            """,
            (y["alias"], y["account_name"], y["ims_name"], y["route"]),
        )

    if active_aliases:
        placeholders = ",".join("?" for _ in active_aliases)
        conn.execute(
            f"DELETE FROM aiai_ims_yard_status WHERE alias NOT IN ({placeholders})",
            active_aliases,
        )
    conn.commit()


def apply_check_result(
    conn: sqlite3.Connection,
    yard: dict[str, str],
    result: dict[str, Any],
    checked_at: str | None = None,
) -> dict[str, Any]:
    """
    Apply hourly check result with 2-strike hysteresis:
      - 1st failure: increment consecutive_failures to 1, do NOT mark DOWN.
      - 2+ consecutive failures: mark status='DOWN', preserve/set down_since.
      - 1st good check: reset consecutive_failures=0, mark status='UP', clear down_since.
    """
    checked_at = checked_at or utc_now_iso()
    conn.row_factory = sqlite3.Row
    prev = conn.execute(
        "SELECT status, consecutive_failures, last_ok_at, last_fail_at, down_since FROM aiai_ims_yard_status WHERE alias = ?",
        (yard["alias"],),
    ).fetchone()

    prev_status = prev["status"] if prev else "UNKNOWN"
    prev_failures = int(prev["consecutive_failures"]) if prev else 0
    last_ok_at = prev["last_ok_at"] if prev else None
    last_fail_at = prev["last_fail_at"] if prev else None
    down_since = prev["down_since"] if prev else None

    if result["ok"]:
        new_failures = 0
        new_status = "UP"
        last_ok_at = checked_at
        down_since = None
    else:
        new_failures = prev_failures + 1
        last_fail_at = checked_at
        if new_failures >= 2:
            new_status = "DOWN"
            down_since = down_since or checked_at
        else:
            new_status = prev_status if prev_status in ("UP", "UNKNOWN") else "UNKNOWN"
            down_since = None

    conn.execute(
        """
        INSERT INTO aiai_ims_yard_status (
            alias, account_name, ims_name, route,
            status, consecutive_failures, last_check_ok,
            last_checked_at, last_ok_at, last_fail_at, down_since,
            last_http_status, last_error, last_latency_ms, last_attempts
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(alias) DO UPDATE SET
            account_name         = excluded.account_name,
            ims_name             = excluded.ims_name,
            route                = excluded.route,
            status               = excluded.status,
            consecutive_failures = excluded.consecutive_failures,
            last_check_ok        = excluded.last_check_ok,
            last_checked_at      = excluded.last_checked_at,
            last_ok_at           = excluded.last_ok_at,
            last_fail_at         = excluded.last_fail_at,
            down_since           = excluded.down_since,
            last_http_status     = excluded.last_http_status,
            last_error           = excluded.last_error,
            last_latency_ms      = excluded.last_latency_ms,
            last_attempts        = excluded.last_attempts
        """,
        (
            yard["alias"],
            yard["account_name"],
            yard["ims_name"],
            yard["route"],
            new_status,
            new_failures,
            1 if result["ok"] else 0,
            checked_at,
            last_ok_at,
            last_fail_at,
            down_since,
            result.get("http_status"),
            result.get("error"),
            result.get("latency_ms"),
            result.get("attempts"),
        ),
    )

    conn.execute(
        """
        INSERT INTO aiai_ims_check_history (
            alias, checked_at, ok, http_status, error, latency_ms,
            attempts, status_after, consecutive_failures
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            yard["alias"],
            checked_at,
            1 if result["ok"] else 0,
            result.get("http_status"),
            result.get("error"),
            result.get("latency_ms"),
            result.get("attempts"),
            new_status,
            new_failures,
        ),
    )

    # Keep recent history bounded
    conn.execute(
        """
        DELETE FROM aiai_ims_check_history
        WHERE id NOT IN (
            SELECT id FROM aiai_ims_check_history ORDER BY id DESC LIMIT 500
        )
        """
    )
    conn.commit()

    return {
        "alias": yard["alias"],
        "status": new_status,
        "consecutive_failures": new_failures,
        "down_since": down_since,
    }


def _update_monitor_state(db_path: str, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = utc_now_iso()
    assignments = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values())
    conn = sqlite3.connect(db_path, timeout=15)
    try:
        conn.execute(f"UPDATE aiai_ims_monitor_state SET {assignments} WHERE id = 1", values)
        conn.commit()
    finally:
        conn.close()


def _monitor_loop(db_path: str) -> None:
    ensure_aiai_tables(db_path)

    while not _stop_event.is_set():
        try:
            yards = fetch_aiai_yards()
        except Exception as exc:
            _update_monitor_state(
                db_path,
                last_cycle_error=f"avai Postgres query failed: {exc}",
                current_alias=None,
            )
            _stop_event.wait(60)
            continue

        conn = sqlite3.connect(db_path, timeout=15)
        try:
            sync_yards_to_db(conn, yards)
        finally:
            conn.close()

        if not yards:
            _update_monitor_state(
                db_path,
                total_yards=0,
                checked_in_cycle=0,
                interval_seconds=0,
                current_alias=None,
                last_cycle_error="No active AutoInventoryAI yards found.",
            )
            _stop_event.wait(300)
            continue

        auth_header = get_blender_auth_header()
        if not auth_header:
            _update_monitor_state(
                db_path,
                total_yards=len(yards),
                checked_in_cycle=0,
                interval_seconds=round(CYCLE_SECONDS / len(yards), 2),
                current_alias=None,
                last_cycle_error="BLENDER_API_AUTH is not configured in .env",
            )
            _stop_event.wait(30)
            continue

        random.shuffle(yards)
        interval = CYCLE_SECONDS / len(yards)
        _update_monitor_state(
            db_path,
            cycle_started_at=utc_now_iso(),
            cycle_finished_at=None,
            total_yards=len(yards),
            checked_in_cycle=0,
            interval_seconds=round(interval, 2),
            current_alias=None,
            last_cycle_error=None,
        )

        for idx, yard in enumerate(yards):
            if _stop_event.is_set():
                break

            # Refresh auth header in case .env was updated without restart
            auth_header = get_blender_auth_header()
            if not auth_header:
                _update_monitor_state(
                    db_path,
                    current_alias=None,
                    last_cycle_error="BLENDER_API_AUTH is not configured in .env",
                )
                break

            _update_monitor_state(db_path, current_alias=yard["alias"])
            tick_start = time.monotonic()

            result = check_yard_connectivity(yard["alias"], yard["route"], auth_header)

            conn = sqlite3.connect(db_path, timeout=15)
            try:
                apply_check_result(conn, yard, result)
            finally:
                conn.close()

            _update_monitor_state(
                db_path,
                checked_in_cycle=idx + 1,
                current_alias=None,
            )

            elapsed = time.monotonic() - tick_start
            sleep_for = max(0.0, interval - elapsed)
            if sleep_for > 0:
                _stop_event.wait(sleep_for)

        if not _stop_event.is_set():
            _update_monitor_state(
                db_path,
                cycle_finished_at=utc_now_iso(),
                current_alias=None,
            )


def start_aiai_monitor(db_path: str) -> bool:
    """Start the background AIAI IMS connectivity monitor thread (idempotent)."""
    global _monitor_started
    if os.environ.get("DISABLE_AIAI_MONITOR") == "1":
        return False

    with _monitor_lock:
        if _monitor_started:
            return False
        ensure_aiai_tables(db_path)
        t = threading.Thread(
            target=_monitor_loop,
            args=(db_path,),
            name="aiai-ims-monitor",
            daemon=True,
        )
        t.start()
        _monitor_started = True
        return True


def get_aiai_connectivity_snapshot(db_path: str) -> dict[str, Any]:
    """Read current monitor status, yard statuses, and recent check history from SQLite."""
    ensure_aiai_tables(db_path)
    conn = sqlite3.connect(db_path, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        yards_rows = conn.execute(
            """
            SELECT alias, account_name, ims_name, route,
                   status, consecutive_failures, last_check_ok,
                   last_checked_at, last_ok_at, last_fail_at, down_since,
                   last_http_status, last_error, last_latency_ms, last_attempts
            FROM aiai_ims_yard_status
            ORDER BY
                CASE status
                    WHEN 'DOWN' THEN 0
                    ELSE 1
                END,
                consecutive_failures DESC,
                alias ASC
            """
        ).fetchall()

        state_row = conn.execute(
            "SELECT * FROM aiai_ims_monitor_state WHERE id = 1"
        ).fetchone()

        history_rows = conn.execute(
            """
            SELECT alias, checked_at, ok, http_status, error, latency_ms,
                   attempts, status_after, consecutive_failures
            FROM aiai_ims_check_history
            WHERE ok = 0 OR status_after = 'UP'
            ORDER BY id DESC
            LIMIT 50
            """
        ).fetchall()
    finally:
        conn.close()

    yards = [dict(r) for r in yards_rows]
    down_count = sum(1 for y in yards if y["status"] == "DOWN")
    watching_count = sum(
        1 for y in yards if y["status"] != "DOWN" and int(y["consecutive_failures"] or 0) == 1
    )
    up_count = sum(
        1 for y in yards if y["status"] == "UP" and int(y["consecutive_failures"] or 0) == 0
    )
    pending_count = sum(
        1 for y in yards if y["status"] == "UNKNOWN" and int(y["consecutive_failures"] or 0) == 0
    )

    state = dict(state_row) if state_row else {}
    state["auth_configured"] = get_blender_auth_header() is not None
    state["monitor_running"] = _monitor_started

    return {
        "success": True,
        "summary": {
            "total": len(yards),
            "down": down_count,
            "watching": watching_count,
            "up": up_count,
            "pending": pending_count,
        },
        "monitor": state,
        "yards": yards,
        "recent_events": [dict(r) for r in history_rows],
    }
