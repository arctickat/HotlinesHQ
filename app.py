"""
RES/RAIS Support Dashboard — Flask App
Backend powered by SQLite (Python built-in sqlite3 module).
External reports use PostgreSQL via psycopg2.
Credentials are loaded from .env (never hardcoded).
"""

import sqlite3
import os
from flask import Flask, render_template, jsonify, g, request, Response
from datetime import datetime
import requests
from aiai_monitor import (
    ensure_aiai_tables,
    get_aiai_connectivity_snapshot,
    start_aiai_monitor,
)

# Load .env credentials securely
from dotenv import load_dotenv
load_dotenv()

try:
    import psycopg2
    import psycopg2.extras
    PG_AVAILABLE = True
except ImportError:
    PG_AVAILABLE = False

try:
    import pymysql
    import pymysql.cursors
    MYSQL_AVAILABLE = True
except ImportError:
    MYSQL_AVAILABLE = False


def get_mysql_connection():
    """Return a new MySQL connection using .env credentials (reloaded dynamically)."""
    load_dotenv(os.path.join(os.path.dirname(__file__), ".env"), override=True)
    return pymysql.connect(
        host=os.getenv("MYSQL_HOST"),
        port=int(os.getenv("MYSQL_PORT", 3306)),
        user=os.getenv("MYSQL_USER"),
        password=os.getenv("MYSQL_PASSWORD"),
        database=os.getenv("MYSQL_DATABASE", "inventories"),
        cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=10,
        autocommit=True
    )


def run_mysql_query(sql, params=None):
    """
    Execute a read-only query against MySQL and return (columns, rows).
    Returns (None, error_message) on failure.
    """
    if not MYSQL_AVAILABLE:
        return None, "pymysql is not installed. Run: pip install pymysql"
    try:
        conn = get_mysql_connection()
        with conn.cursor() as cur:
            cur.execute(sql, params or ())
            rows = cur.fetchall()
            columns = [desc[0] for desc in cur.description] if cur.description else []
        conn.close()
        return columns, [dict(r) for r in rows]
    except Exception as e:
        return None, str(e)



def get_pg_connection():
    """Return a new PostgreSQL connection using .env credentials (reloaded dynamically)."""
    # Force reload of .env file in case credentials were updated without app restart
    load_dotenv(os.path.join(os.path.dirname(__file__), ".env"), override=True)
    return psycopg2.connect(
        host=os.getenv("PG_HOST"),
        port=int(os.getenv("PG_PORT", 5432)),
        dbname=os.getenv("PG_DATABASE"),
        user=os.getenv("PG_USER"),
        password=os.getenv("PG_PASSWORD"),
        connect_timeout=10,
    )


def run_pg_query(sql, params=None):
    """
    Execute a read-only PostgreSQL query and return (columns, rows).
    Returns (None, error_message) on failure.
    """
    if not PG_AVAILABLE:
        return None, "psycopg2 is not installed. Run: pip install psycopg2-binary"
    try:
        conn = get_pg_connection()
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(sql, params or ())
        rows = cur.fetchall()
        columns = [desc[0] for desc in cur.description] if cur.description else []
        cur.close()
        conn.close()
        return columns, [dict(r) for r in rows]
    except Exception as e:
        return None, str(e)


def run_pg_execute(sql, params=None):
    """
    Execute a write/update query on PostgreSQL with commit.
    Returns (rowcount, None) on success or (None, error_message) on failure.
    """
    if not PG_AVAILABLE:
        return None, "psycopg2 is not installed. Run: pip install psycopg2-binary"
    try:
        conn = get_pg_connection()
        cur = conn.cursor()
        cur.execute(sql, params or ())
        rowcount = cur.rowcount
        conn.commit()
        cur.close()
        conn.close()
        return rowcount, None
    except Exception as e:
        return None, str(e)


app = Flask(__name__)

# ---------------------------------------------------------------------------
# Database configuration
# ---------------------------------------------------------------------------

DB_PATH = os.path.join(os.path.dirname(__file__), "nexus.db")


def get_db() -> sqlite3.Connection:
    """Return a per-request SQLite connection stored on Flask's g object."""
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, detect_types=sqlite3.PARSE_DECLTYPES)
        g.db.row_factory = sqlite3.Row  # access columns by name
    return g.db


@app.teardown_appcontext
def close_db(exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


# ---------------------------------------------------------------------------
# Schema creation & seed data
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    initials   TEXT NOT NULL,
    role       TEXT NOT NULL,
    department TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'online',
    email      TEXT NOT NULL,
    color      TEXT NOT NULL DEFAULT '#3b82f6'
);

CREATE TABLE IF NOT EXISTS projects (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    description TEXT,
    progress    INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL DEFAULT 'backlog',
    assignee    TEXT NOT NULL,
    priority    TEXT NOT NULL DEFAULT 'medium',
    due_date    TEXT
);

CREATE TABLE IF NOT EXISTS tickets (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    subject    TEXT NOT NULL,
    assignee   TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'open',
    priority   TEXT NOT NULL DEFAULT 'medium',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS activity (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    icon      TEXT NOT NULL DEFAULT '📌',
    text      TEXT NOT NULL,
    actor     TEXT NOT NULL,
    time_ago  TEXT NOT NULL,
    type      TEXT NOT NULL DEFAULT 'general'
);

-- Sentinel row: if this table exists and has a row, seed data was already inserted
CREATE TABLE IF NOT EXISTS seed_guard (
    id   INTEGER PRIMARY KEY,
    done INTEGER NOT NULL DEFAULT 1
);
"""

SEED_USERS = [
    ("Jamie Doe",     "JD", "Administrator",       "Operations",  "online",  "jamie@nexus.io",   "#3b82f6"),
    ("Alex Rivera",   "AR", "Lead Engineer",        "Engineering", "online",  "alex@nexus.io",    "#8b5cf6"),
    ("Maya Patel",    "MP", "Senior Designer",      "Design",      "online",  "maya@nexus.io",    "#ec4899"),
    ("Chris Lee",     "CL", "Full-Stack Engineer",  "Engineering", "away",    "chris@nexus.io",   "#10b981"),
    ("Sam Nguyen",    "SN", "Data Engineer",        "Engineering", "online",  "sam@nexus.io",     "#f59e0b"),
    ("Jordan Kim",    "JK", "DevOps Engineer",      "Engineering", "offline", "jordan@nexus.io",  "#06b6d4"),
    ("Priya Sharma",  "PS", "Product Manager",      "Product",     "online",  "priya@nexus.io",   "#f97316"),
    ("Morgan Blake",  "MB", "Security Analyst",     "Operations",  "online",  "morgan@nexus.io",  "#ef4444"),
    ("Avery Johnson", "AJ", "UX Researcher",        "Design",      "away",    "avery@nexus.io",   "#a855f7"),
    ("Taylor Wright", "TW", "Backend Engineer",     "Engineering", "online",  "taylor@nexus.io",  "#14b8a6"),
    ("Casey Brooks",  "CB", "Product Designer",     "Design",      "offline", "casey@nexus.io",   "#d946ef"),
    ("Riley Foster",  "RF", "Project Coordinator",  "Operations",  "online",  "riley@nexus.io",   "#0ea5e9"),
    ("Drew Martinez", "DM", "QA Engineer",          "Engineering", "online",  "drew@nexus.io",    "#84cc16"),
    ("Skyler Adams",  "SA", "Product Analyst",      "Product",     "away",    "skyler@nexus.io",  "#fb923c"),
]

SEED_PROJECTS = [
    ("Nexus Redesign",        "Full UI/UX overhaul of the internal dashboard",          72,  "in_progress", "Maya Patel",    "high",   "2026-12-15"),
    ("API v3 Migration",      "Migrate all endpoints to RESTful API v3",                45,  "in_progress", "Alex Rivera",   "high",   "2027-01-20"),
    ("Mobile App — iOS",      "Native iOS app for field teams",                         90,  "review",      "Chris Lee",     "medium", "2026-11-30"),
    ("Data Warehouse ETL",    "Build ETL pipelines into Snowflake",                     30,  "in_progress", "Sam Nguyen",    "medium", "2027-02-10"),
    ("SSO Integration",       "Single sign-on via Okta",                               100, "done",        "Jordan Kim",    "high",   "2026-10-01"),
    ("Onboarding Flow v3",    "Redesign new-user onboarding wizard",                    15,  "backlog",     "Priya Sharma",  "low",    "2027-03-01"),
    ("Security Audit 2026",   "Annual penetration testing & compliance audit",          60,  "review",      "Morgan Blake",  "high",   "2026-12-01"),
    ("Analytics Dashboard",   "Executive-level KPI reporting dashboard",                5,   "backlog",     "Avery Johnson", "medium", "2027-04-15"),
    ("Billing System Update", "Stripe integration & invoice automation",                80,  "review",      "Taylor Wright", "high",   "2026-11-25"),
    ("Slack Bot Integration", "Internal Slack bot for ticket management",               55,  "in_progress", "Sam Nguyen",    "low",    "2026-12-20"),
    ("Legacy DB Cleanup",     "Decommission MySQL 5.7 tables",                         100, "done",        "Jordan Kim",    "medium", "2026-09-15"),
    ("CI/CD Pipeline Upgrade","Migrate from Jenkins to GitHub Actions",                  0,  "backlog",     "Chris Lee",     "low",    "2027-05-01"),
]

SEED_TICKETS = [
    ("Login page timeout on mobile",          "Alex Rivera",  "in_progress", "high",   "2026-11-15"),
    ("PDF export fails for large reports",     "Sam Nguyen",   "open",        "medium", "2026-11-14"),
    ("Dark mode flicker on first load",        "Chris Lee",    "resolved",    "low",    "2026-11-13"),
    ("Notification badge count incorrect",     "Maya Patel",   "open",        "low",    "2026-11-12"),
    ("API rate limit errors during peak hours","Jordan Kim",   "in_progress", "high",   "2026-11-11"),
    ("Team page search not filtering roles",   "Priya Sharma", "resolved",    "medium", "2026-11-10"),
]

SEED_ACTIVITY = [
    ("🚀", "Production deploy v2.4.1 completed successfully", "CI/CD Bot",   "2 min ago",  "deploy"),
    ("🎫", "Ticket #2041 — Login page timeout resolved",      "Alex Rivera", "14 min ago", "ticket"),
    ("👤", "New team member onboarded: Priya Sharma",         "HR System",   "1 hr ago",   "user"),
    ("⚠️", "High CPU alert on web-server-03 cleared",         "Monitoring",  "2 hr ago",   "alert"),
    ("🚀", "Staging deploy v2.4.2-rc1 started",               "CI/CD Bot",   "3 hr ago",   "deploy"),
    ("🎫", "Ticket #2038 — PDF export bug reported",          "Sam Nguyen",  "4 hr ago",   "ticket"),
    ("💬", "Design review completed for Onboarding v3",       "Maya Patel",  "5 hr ago",   "comment"),
    ("🔀", "PR #489 merged: Add dark mode toggle",            "Chris Lee",   "6 hr ago",   "merge"),
]


def init_db():
    """Create tables and seed initial data (idempotent)."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    # Create all tables
    cur.executescript(SCHEMA)
    ensure_aiai_tables(DB_PATH)

    # Only seed once — check sentinel
    row = cur.execute("SELECT done FROM seed_guard WHERE id = 1").fetchone()
    if row is not None:
        conn.close()
        return  # already seeded

    # Insert seed data
    cur.executemany(
        "INSERT INTO users (name, initials, role, department, status, email, color) VALUES (?,?,?,?,?,?,?)",
        SEED_USERS,
    )
    cur.executemany(
        "INSERT INTO projects (name, description, progress, status, assignee, priority, due_date) VALUES (?,?,?,?,?,?,?)",
        SEED_PROJECTS,
    )
    cur.executemany(
        "INSERT INTO tickets (subject, assignee, status, priority, created_at) VALUES (?,?,?,?,?)",
        SEED_TICKETS,
    )
    cur.executemany(
        "INSERT INTO activity (icon, text, actor, time_ago, type) VALUES (?,?,?,?,?)",
        SEED_ACTIVITY,
    )

    # Mark seeded
    cur.execute("INSERT INTO seed_guard (id, done) VALUES (1, 1)")
    conn.commit()
    conn.close()
    print("[Nexus] Database initialised and seeded at:", DB_PATH)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/")
def dashboard():
    db = get_db()
    tickets = db.execute(
        "SELECT id, subject, assignee, status, priority FROM tickets ORDER BY id DESC LIMIT 6"
    ).fetchall()
    today = datetime.now().strftime("%A, %B %d, %Y")
    return render_template("dashboard.html", today=today, tickets=tickets)


@app.route("/team")
def team():
    return render_template("team.html")


@app.route("/projects")
def projects():
    return render_template("projects.html")


@app.route("/support-tools")
@app.route("/pricing-tool-sql-tools")
def pricing_tool_sql_tools():
    return render_template("Pricing_Tool_SQL_Tools.html")


@app.route("/tools/pricing/part-types-remaining")
def tool_part_types_remaining():
    return render_template("part_types_remaining.html")


@app.route("/pt-queries")
def pt_queries_page():
    return render_template("PT_Queries.html")


@app.route("/tradelink-signups")
def tradelink_signups_page():
    return render_template("tradelink_signups.html")



@app.route("/alerts")
@app.route("/alerts/pricing-tool")
def alerts_page():
    return render_template("alerts.html")


@app.route("/alerts/autoinventoryai")
def alerts_autoinventoryai_page():
    return render_template("alerts_autoinventoryai.html")


@app.route("/api/alerts/autoinventoryai/ims-connectivity", methods=["GET"])
def api_aiai_ims_connectivity():
    """Return cached AutoInventoryAI IMS connectivity monitor state and yard statuses."""
    snapshot = get_aiai_connectivity_snapshot(DB_PATH)
    return jsonify(snapshot)


@app.route("/alerts/autovalueai")
def alerts_autovalueai_page():
    return render_template("alerts_autovalueai.html")



SECRET_TARGET = "https://secret.recyclersai.com"

@app.route("/secret")
def secret_view():
    """Renders the dashboard layout with the secret tool embedded in the main content pane."""
    return render_template("secret.html")


@app.route("/secret-proxy", defaults={"subpath": ""}, methods=["GET", "POST"])
@app.route("/secret-proxy/<path:subpath>", methods=["GET", "POST"])
def secret_proxy(subpath):
    """
    Reverse proxies requests to secret.recyclersai.com, stripping
    X-Frame-Options and frame-ancestors CSP so it can embed seamlessly
    alongside the sidebar.
    """
    target_url = f"{SECRET_TARGET}/{subpath}"
    if request.query_string:
        target_url = f"{target_url}?{request.query_string.decode('utf-8')}"

    # Forward headers
    excluded_req_headers = ["host", "content-length"]
    headers = {k: v for k, v in request.headers if k.lower() not in excluded_req_headers}

    try:
        resp = requests.request(
            method=request.method,
            url=target_url,
            headers=headers,
            data=request.get_data(),
            cookies=request.cookies,
            allow_redirects=True,
            timeout=15
        )

        content = resp.content
        excluded_resp_headers = [
            "content-encoding", "content-length", "transfer-encoding", "connection",
            "x-frame-options", "content-security-policy"
        ]
        resp_headers = [(k, v) for k, v in resp.headers.items() if k.lower() not in excluded_resp_headers]

        # In HTML responses, rewrite root-relative asset URLs so they route through /secret-proxy/
        content_type = resp.headers.get("content-type", "")
        if "text/html" in content_type:
            text = content.decode("utf-8", errors="ignore")
            # Replace /assets/ with /secret-proxy/assets/
            text = text.replace('href="/assets/', 'href="/secret-proxy/assets/')
            text = text.replace('src="/assets/', 'src="/secret-proxy/assets/')
            text = text.replace('href="/favicon.ico', 'href="/secret-proxy/favicon.ico')
            text = text.replace('action="/', 'action="/secret-proxy/')
            text = text.replace('href="/new', 'href="/secret-proxy/new')
            content = text.encode("utf-8")

        response = Response(content, status=resp.status_code, headers=resp_headers)
        # Forward Set-Cookie
        if "Set-Cookie" in resp.headers:
            response.headers["Set-Cookie"] = resp.headers["Set-Cookie"]
        return response
    except Exception as e:
        return f"Error connecting to secret service: {e}", 502

# ==========================================
# Base64 routes
# ==========================================
BASE64_SERVICE_HOST = "http://10.240.0.26:3000"
BASE64_TARGET = "http://10.240.0.26:3000/base64-generator.html"

@app.route("/base64-generator")
def base64_view():
    """Renders the dashboard layout with the base64 key generator tool embedded in the main content pane."""
    return render_template("base64-generator.html")


@app.route("/base64-proxy", defaults={"subpath": ""}, methods=["GET", "POST"])
@app.route("/base64-proxy/<path:subpath>", methods=["GET", "POST"])
def base64_proxy(subpath):
    """
    Reverse proxies requests to http://10.240.0.26:3000, stripping
    X-Frame-Options and frame-ancestors CSP so it can embed seamlessly
    alongside the sidebar.
    """
    if subpath:
        target_url = f"{BASE64_SERVICE_HOST}/{subpath}"
    else:
        target_url = f"{BASE64_TARGET}"

    if request.query_string:
        target_url = f"{target_url}?{request.query_string.decode('utf-8')}"

    # Forward headers
    excluded_req_headers = ["host", "content-length"]
    headers = {k: v for k, v in request.headers if k.lower() not in excluded_req_headers}

    try:
        resp = requests.request(
            method=request.method,
            url=target_url,
            headers=headers,
            data=request.get_data(),
            cookies=request.cookies,
            allow_redirects=True,
            timeout=15
        )

        content = resp.content
        excluded_resp_headers = [
            "content-encoding", "content-length", "transfer-encoding", "connection",
            "x-frame-options", "content-security-policy"
        ]
        resp_headers = [(k, v) for k, v in resp.headers.items() if k.lower() not in excluded_resp_headers]

        # In HTML responses, rewrite root-relative asset and API URLs so they route through /base64-proxy/
        content_type = resp.headers.get("content-type", "")
        if "text/html" in content_type:
            text = content.decode("utf-8", errors="ignore")
            # Replace /api/ with /base64-proxy/api/
            text = text.replace('"/api/', '"/base64-proxy/api/')
            text = text.replace("'/api/", "'/base64-proxy/api/")
            # Replace /assets/ with /base64-proxy/assets/
            text = text.replace('href="/assets/', 'href="/base64-proxy/assets/')
            text = text.replace('src="/assets/', 'src="/base64-proxy/assets/')
            text = text.replace('href="/favicon.ico', 'href="/base64-proxy/favicon.ico')
            text = text.replace('action="/', 'action="/base64-proxy/')
            text = text.replace('href="/new', 'href="/base64-proxy/new')
            content = text.encode("utf-8")

        response = Response(content, status=resp.status_code, headers=resp_headers)
        # Forward Set-Cookie
        if "Set-Cookie" in resp.headers:
            response.headers["Set-Cookie"] = resp.headers["Set-Cookie"]
        return response
    except Exception as e:
        return f"Error connecting to base64 service: {e}", 502


# Pre-defined PostgreSQL report queries mapped by tool & report_id
REPORT_QUERIES = {
    "pricing_overview": {
        "title": "Pricing: Recent Listings & Margin Check",
        "sql": """
            SELECT id, vin, make, model, year, list_price, wholesale_price,
                   (list_price - wholesale_price) AS margin, updated_at
            FROM vehicle_pricing
            ORDER BY updated_at DESC
            LIMIT 25;
        """
    },
    "pricing_outliers": {
        "title": "Pricing: Price Discrepancies & Stale Repricing",
        "sql": """
            SELECT vin, make, model, year, list_price, market_average,
                   ROUND(((list_price - market_average) / NULLIF(market_average, 0) * 100), 2) AS diff_pct
            FROM vehicle_pricing
            WHERE ABS(list_price - market_average) > 2000
            ORDER BY diff_pct DESC
            LIMIT 25;
        """
    },
    "autovalue_recent": {
        "title": "AutoValueAI: Recent Model Valuations",
        "sql": """
            SELECT valuation_id, vin, estimated_value, confidence_score, model_version, created_at
            FROM ai_valuations
            ORDER BY created_at DESC
            LIMIT 25;
        """
    },
    "autovalue_low_confidence": {
        "title": "AutoValueAI: Low Confidence Valuations (Needs Review)",
        "sql": """
            SELECT valuation_id, vin, estimated_value, confidence_score, flags, created_at
            FROM ai_valuations
            WHERE confidence_score < 0.70
            ORDER BY confidence_score ASC
            LIMIT 25;
        """
    },
    "inventory_summary": {
        "title": "AutoInventoryAI: Stock Levels by Lot & Category",
        "sql": """
            SELECT lot_location, category, COUNT(*) AS vehicle_count,
                   AVG(days_on_lot) AS avg_days_on_lot
            FROM inventory_items
            GROUP BY lot_location, category
            ORDER BY lot_location, vehicle_count DESC;
        """
    },
    "inventory_aging": {
        "title": "AutoInventoryAI: Aging Inventory (> 60 Days)",
        "sql": """
            SELECT stock_no, vin, make, model, year, days_on_lot, lot_location, status
            FROM inventory_items
            WHERE days_on_lot > 60
            ORDER BY days_on_lot DESC
            LIMIT 25;
        """
    }
}


@app.route("/api/pricing/part-types-remaining", methods=["POST"])
def api_pricing_part_types_remaining():
    """
    Executes the 'Part Types Remaining' query with parameterized alias.
    Returns:
      1. summary: { active_part_types, inventoried_part_types, inventoried_not_active }
      2. unactivated_list: list of part types inventoried but not active
    """
    data = request.get_json(silent=True) or {}
    alias = data.get("alias", "").strip()

    if not alias:
        return jsonify({"success": False, "error": "Please provide an alias value."}), 400

    # 1. Summary Counts Query
    summary_sql = """
        WITH active AS (
          SELECT DISTINCT part_type
          FROM res_included_part_types
          WHERE alias = %s AND activated = 1
        ),
        inv AS (
          SELECT part_type, MAX(part_type_name) AS part_type_name, COUNT(*) AS part_count
          FROM inventory
          WHERE alias = %s AND COALESCE(excluded, 0) = 0
          GROUP BY part_type
        )
        SELECT
          (SELECT COUNT(*) FROM active) AS active_part_types,
          (SELECT COUNT(*) FROM inv) AS inventoried_part_types,
          (SELECT COUNT(*) FROM inv WHERE part_type NOT IN (SELECT part_type FROM active)) AS inventoried_not_active;
    """

    # 2. Detailed unactivated part types list
    detail_sql = """
        WITH active AS (
          SELECT DISTINCT part_type
          FROM res_included_part_types
          WHERE alias = %s AND activated = 1
        ),
        inv AS (
          SELECT part_type, MAX(part_type_name) AS part_type_name, COUNT(*) AS part_count
          FROM inventory
          WHERE alias = %s AND COALESCE(excluded, 0) = 0
          GROUP BY part_type
        )
        SELECT part_type, part_type_name, part_count
        FROM inv
        WHERE part_type NOT IN (SELECT part_type FROM active)
        ORDER BY part_count DESC, part_type_name ASC;
    """

    # Execute summary query
    cols_sum, rows_sum = run_pg_query(summary_sql, (alias, alias))
    if cols_sum is None:
        return jsonify({"success": False, "error": rows_sum}), 400

    # Execute detail query
    cols_det, rows_det = run_pg_query(detail_sql, (alias, alias))
    if cols_det is None:
        return jsonify({"success": False, "error": rows_det}), 400

    summary_data = rows_sum[0] if rows_sum else {
        "active_part_types": 0,
        "inventoried_part_types": 0,
        "inventoried_not_active": 0
    }

    return jsonify({
        "success": True,
        "alias": alias,
        "summary": summary_data,
        "items": rows_det,
        "item_count": len(rows_det)
    })


@app.route("/api/pricing/mass-change-settings/preview", methods=["POST"])
def api_pricing_mass_change_preview():
    """Returns rows that will be touched by the selected mass update setting."""
    data = request.get_json(silent=True) or {}
    alias = data.get("alias", "").strip()
    setting = data.get("setting", "").strip()

    if not alias:
        return jsonify({"success": False, "error": "Please provide an alias value."}), 400

    if setting == "markup_discount_zero":
        sql = """
            SELECT alias, part_type, vcs_markup_limit, vcs_discount_limit, activated, last_mod_date
            FROM res_included_part_types
            WHERE alias = %s AND activated = 1
            ORDER BY part_type;
        """
    elif setting == "deviation_percentage":
        sql = """
            SELECT alias, part_type, price_deviation_stop_limit, deviation_dollar_limit,
                   deviation_percent_limit, activated, last_mod_date
            FROM res_included_part_types
            WHERE alias = %s AND activated = 1
            ORDER BY part_type;
        """
    elif setting == "small_parts_only":
        sql = """
            SELECT rit.part_type,
                   (SELECT description FROM part_types pt 
                    WHERE pt.part_type = rit.part_type::integer 
                      AND pt.alias_flag = 0 AND pt.delete_flag = 0 
                    LIMIT 1) AS description,
                   rit.u_age_adjustment_6mo, rit.u_age_adjustment_12mo, 
                   rit.u_age_adjustment_18mo, rit.u_age_adjustment_2years
            FROM res_included_part_types rit
            WHERE rit.alias = %s
              AND rit.part_type IN (
                  SELECT part_type::text FROM part_types
                  WHERE alias_flag = 0 AND delete_flag = 0
                    AND part_type NOT IN (300,400,412,434,435,440,104,105,110,114,117,120,128,130,140,155,160,166,170,190)
              )
            ORDER BY rit.part_type::integer;
        """
    else:
        return jsonify({"success": False, "error": f"Invalid setting: {setting}"}), 400

    columns, rows = run_pg_query(sql, (alias,))
    if columns is None:
        return jsonify({"success": False, "error": rows}), 400

    return jsonify({
        "success": True,
        "alias": alias,
        "setting": setting,
        "columns": columns,
        "rows": rows,
        "row_count": len(rows)
    })


@app.route("/api/pricing/mass-change-settings/apply", methods=["POST"])
def api_pricing_mass_change_apply():
    """Applies the selected mass update setting to the PostgreSQL database."""
    data = request.get_json(silent=True) or {}
    alias = data.get("alias", "").strip()
    setting = data.get("setting", "").strip()

    if not alias:
        return jsonify({"success": False, "error": "Please provide an alias value."}), 400

    if setting == "markup_discount_zero":
        try:
            markup_val = float(data.get("markup_limit", 0))
            discount_val = float(data.get("discount_limit", 0))
        except (ValueError, TypeError):
            return jsonify({"success": False, "error": "Invalid markup or discount value."}), 400

        sql = """
            UPDATE res_included_part_types
            SET vcs_markup_limit = %s,
                vcs_discount_limit = %s,
                last_mod_date = to_char(now(), 'YYYY-MM-DD HH24:MI:SS')
            WHERE alias = %s AND activated = 1;
        """
        params = (markup_val, discount_val, alias)
        action_desc = f"VCS Markup Limit set to {markup_val} & VCS Discount Limit set to {discount_val}"


    elif setting == "deviation_percentage":
        try:
            percent_val = float(data.get("percent_limit", 3))
        except (ValueError, TypeError):
            return jsonify({"success": False, "error": "Invalid percent limit value."}), 400

        sql = """
            UPDATE res_included_part_types
            SET price_deviation_stop_limit = 'percentages',
                deviation_percent_limit = %s,
                last_mod_date = to_char(now(), 'YYYY-MM-DD HH24:MI:SS')
            WHERE alias = %s AND activated = 1;
        """
        params = (percent_val, alias)
        action_desc = f"Price Deviation Limit set to percentages ({percent_val}%)"

    elif setting == "small_parts_only":
        try:
            adj_6mo = int(data.get("adj_6mo", 3))
            adj_12mo = int(data.get("adj_12mo", 6))
            adj_18mo = int(data.get("adj_18mo", 9))
            adj_2years = int(data.get("adj_2years", 12))
        except (ValueError, TypeError):
            return jsonify({"success": False, "error": "Invalid age adjustment values. Must be integers."}), 400

        sql = """
            UPDATE res_included_part_types
            SET u_age_adjustment_6mo  = %s, w_age_adjustment_6mo  = %s, s_age_adjustment_6mo  = %s, y_age_adjustment_6mo  = %s,
                u_age_adjustment_12mo = %s, w_age_adjustment_12mo = %s, s_age_adjustment_12mo = %s, y_age_adjustment_12mo = %s,
                u_age_adjustment_18mo = %s, w_age_adjustment_18mo = %s, s_age_adjustment_18mo = %s, y_age_adjustment_18mo = %s,
                u_age_adjustment_2years = %s, w_age_adjustment_2years = %s, s_age_adjustment_2years = %s, y_age_adjustment_2years = %s,
                last_mod_date = to_char(now(), 'YYYY-MM-DD HH24:MI:SS')
            WHERE alias = %s
              AND part_type IN (
                  SELECT part_type::text FROM part_types
                  WHERE alias_flag = 0 AND delete_flag = 0
                    AND part_type NOT IN (300,400,412,434,435,440,104,105,110,114,117,120,128,130,140,155,160,166,170,190)
              );
        """
        params = (
            adj_6mo, adj_6mo, adj_6mo, adj_6mo,
            adj_12mo, adj_12mo, adj_12mo, adj_12mo,
            adj_18mo, adj_18mo, adj_18mo, adj_18mo,
            adj_2years, adj_2years, adj_2years, adj_2years,
            alias
        )
        action_desc = f"Small Parts Age Adjustments set to (6mo={adj_6mo}, 12mo={adj_12mo}, 18mo={adj_18mo}, 2yr={adj_2years})"

    else:
        return jsonify({"success": False, "error": f"Invalid setting: {setting}"}), 400

    rowcount, error = run_pg_execute(sql, params)
    if error is not None:
        return jsonify({"success": False, "error": error}), 400

    return jsonify({
        "success": True,
        "alias": alias,
        "setting": setting,
        "rows_updated": rowcount,
        "message": f"Successfully updated {rowcount} row(s) for alias '{alias}' ({action_desc})."
    })


# ---------------------------------------------------------------------------
# Alerts & Unpriced Yards API (MySQL)
# ---------------------------------------------------------------------------

ALERTS_BASE_CTE = """
WITH settled AS (
  SELECT report_date AS settled_date
  FROM respriced_usage_summary
  GROUP BY report_date
  HAVING SUM(parts_updated) > 0
  ORDER BY report_date DESC
  LIMIT 1
),
eligible AS (
  SELECT alias FROM res_rpt_config_history
  WHERE config_date = (SELECT MAX(config_date) FROM res_rpt_config_history)
),
last_priced AS (
  SELECT u.alias, MAX(u.report_date) AS last_priced_date
  FROM respriced_usage_summary u, settled s
  WHERE u.parts_updated > 0 AND u.report_date <= s.settled_date
  GROUP BY u.alias
),
detail AS (
  SELECT e.alias,
         s.settled_date,
         lp.last_priced_date,
         CASE WHEN lp.last_priced_date IS NULL THEN NULL
              ELSE DATEDIFF(s.settled_date, lp.last_priced_date) END AS days_since_priced
  FROM eligible e
  CROSS JOIN settled s
  LEFT JOIN last_priced lp ON lp.alias = e.alias
)
"""

@app.route("/api/alerts/summary", methods=["GET"])
def api_alerts_summary():
    """Runs the 4 summary count tiles against MySQL inventories."""
    sql = ALERTS_BASE_CTE + """
    SELECT
      COALESCE(SUM(days_since_priced IS NULL), 0)                                      AS never_priced_count,
      COALESCE(SUM(days_since_priced >= 2 AND days_since_priced <= 6), 0)              AS stale_2day_count,
      COALESCE(SUM(days_since_priced >= 7 AND days_since_priced <= 30), 0)             AS stale_7day_count,
      COALESCE(SUM(days_since_priced > 30), 0)                                         AS stale_30day_count,
      COUNT(*)                                                                         AS total_eligible_yards,
      (SELECT settled_date FROM settled LIMIT 1)                                       AS settled_date
    FROM detail;
    """
    cols, rows = run_mysql_query(sql)
    if cols is None:
        return jsonify({"success": False, "error": rows}), 400

    data = rows[0] if rows else {
        "never_priced_count": 0,
        "stale_2day_count": 0,
        "stale_7day_count": 0,
        "stale_30day_count": 0,
        "total_eligible_yards": 0,
        "settled_date": None
    }

    # Format date if date object
    if data.get("settled_date"):
        data["settled_date"] = str(data["settled_date"])

    return jsonify({"success": True, "summary": data})


@app.route("/api/alerts/detail/<tile_key>", methods=["GET"])
def api_alerts_detail(tile_key):
    """
    Returns the list of yards (alias, last_priced_date, days_since_priced)
    matching the clicked tile filter:
      - 'never': never priced (NULL)
      - '2day': 2 to 6 days past due
      - '7day': 7 to 30 days past due
      - '30day': 30+ days past due (> 30 days)
    """
    where_map = {
        "never": "WHERE days_since_priced IS NULL",
        "2day":  "WHERE days_since_priced >= 2 AND days_since_priced <= 6",
        "7day":  "WHERE days_since_priced >= 7 AND days_since_priced <= 30",
        "30day": "WHERE days_since_priced > 30",
        "all":   ""
    }

    if tile_key not in where_map:
        return jsonify({"success": False, "error": f"Invalid tile key: {tile_key}"}), 400

    where_clause = where_map[tile_key]

    sql = ALERTS_BASE_CTE + f"""
    SELECT alias, last_priced_date, days_since_priced
    FROM detail
    {where_clause}
    ORDER BY days_since_priced IS NULL DESC, days_since_priced DESC, alias ASC;
    """

    cols, rows = run_mysql_query(sql)
    if cols is None:
        return jsonify({"success": False, "error": rows}), 400

    # Format any date objects into strings for JSON serialization
    for r in rows:
        if r.get("last_priced_date") is not None:
            r["last_priced_date"] = str(r["last_priced_date"])

    return jsonify({
        "success": True,
        "tile_key": tile_key,
        "rows": rows,
        "count": len(rows)
    })


# ---------------------------------------------------------------------------
# Active Part Types Decrease Alerts API (PostgreSQL)
# ---------------------------------------------------------------------------

@app.route("/api/alerts/part-types-decrease/summary", methods=["GET"])
def api_alerts_part_types_decrease_summary():
    """Returns summary of yards with decreased/deactivated active part types over 2d, 7d, and 30d."""
    sql = """
    SELECT 
        COUNT(DISTINCT alias) FILTER (WHERE deactivated_2d > 0) AS yards_2d,
        COUNT(DISTINCT alias) FILTER (WHERE deactivated_7d > 0) AS yards_7d,
        COUNT(DISTINCT alias) FILTER (WHERE deactivated_30d > 0) AS yards_30d,
        COALESCE(SUM(deactivated_2d), 0) AS parts_decreased_2d,
        COALESCE(SUM(deactivated_7d), 0) AS parts_decreased_7d,
        COALESCE(SUM(deactivated_30d), 0) AS parts_decreased_30d
    FROM (
        SELECT 
            alias,
            COUNT(*) FILTER (WHERE activated = 0 AND last_mod_date >= (now() - interval '2 days')::text) AS deactivated_2d,
            COUNT(*) FILTER (WHERE activated = 0 AND last_mod_date >= (now() - interval '7 days')::text) AS deactivated_7d,
            COUNT(*) FILTER (WHERE activated = 0 AND last_mod_date >= (now() - interval '30 days')::text) AS deactivated_30d
        FROM res_included_part_types
        GROUP BY alias
    ) sub;
    """
    cols, rows = run_pg_query(sql)
    if cols is None:
        return jsonify({"success": False, "error": rows}), 400

    row = rows[0] if rows else {}
    return jsonify({
        "success": True,
        "summary": {
            "yards_2d": int(row.get("yards_2d") or 0),
            "yards_7d": int(row.get("yards_7d") or 0),
            "yards_30d": int(row.get("yards_30d") or 0),
            "parts_decreased_2d": int(row.get("parts_decreased_2d") or 0),
            "parts_decreased_7d": int(row.get("parts_decreased_7d") or 0),
            "parts_decreased_30d": int(row.get("parts_decreased_30d") or 0)
        }
    })


@app.route("/api/alerts/part-types-decrease/detail/<period_key>", methods=["GET"])
def api_alerts_part_types_decrease_detail(period_key):
    """
    Returns accounts with decreases in active part types for the specified timeframe.
    period_key can be 'all', '2day', '7day', or '30day'
    """
    if period_key == "2day":
        days = "2 days"
        filter_col = "deactivated_2d"
    elif period_key == "7day":
        days = "7 days"
        filter_col = "deactivated_7d"
    elif period_key == "30day":
        days = "30 days"
        filter_col = "deactivated_30d"
    else:
        # Default 'all' - any deactivated parts in last 30 days or overall
        days = "30 days"
        filter_col = "deactivated_30d"

    sql = f"""
    SELECT 
        alias,
        COUNT(*) FILTER (WHERE activated = 1) AS current_active,
        COUNT(*) FILTER (WHERE activated = 0 AND last_mod_date >= (now() - interval '2 days')::text) AS deactivated_2d,
        COUNT(*) FILTER (WHERE activated = 0 AND last_mod_date >= (now() - interval '7 days')::text) AS deactivated_7d,
        COUNT(*) FILTER (WHERE activated = 0 AND last_mod_date >= (now() - interval '30 days')::text) AS deactivated_30d,
        MAX(CASE WHEN activated = 0 THEN last_mod_date ELSE NULL END) AS latest_deactivation_date
    FROM res_included_part_types
    GROUP BY alias
    HAVING COUNT(*) FILTER (WHERE activated = 0 AND last_mod_date >= (now() - interval '{days}')::text) > 0
    ORDER BY {filter_col} DESC, alias ASC;
    """

    cols, rows = run_pg_query(sql)
    if cols is None:
        return jsonify({"success": False, "error": rows}), 400

    return jsonify({
        "success": True,
        "period_key": period_key,
        "rows": rows,
        "row_count": len(rows)
    })


# ---------------------------------------------------------------------------
# Yards without Days In Stock Discounts Alerts API (PostgreSQL)
# ---------------------------------------------------------------------------

DAYS_IN_STOCK_ALERTS_SQL = """
WITH active_yards AS (
  SELECT DISTINCT UPPER(TRIM(alias)) AS alias
  FROM public.res_repricing_config
  WHERE participant = 1
    AND update_ims = 1
    AND alias IS NOT NULL
),
flagged AS (
  SELECT rit.alias,
         rit.activated,
         EXISTS (
           SELECT 1 FROM jsonb_each_text(to_jsonb(rit)) kv
           WHERE kv.key LIKE '%%age_adjustment%%'
             AND kv.value IS NOT NULL
             AND kv.value <> '0'
         ) AS has_age_discount
  FROM res_included_part_types rit
  JOIN active_yards ay ON UPPER(TRIM(rit.alias)) = ay.alias
  WHERE rit.alias IS NOT NULL
)
SELECT alias,
       COUNT(*) FILTER (WHERE activated = 1) AS active_part_types,
       COUNT(*) FILTER (WHERE activated = 1 AND has_age_discount) AS active_with_discount,
       ROUND(100.0 * COUNT(*) FILTER (WHERE activated = 1 AND has_age_discount)
             / NULLIF(COUNT(*) FILTER (WHERE activated = 1), 0), 1) AS pct_with_discount
FROM flagged
GROUP BY alias
HAVING COUNT(*) FILTER (WHERE activated = 1) > 0
   AND (100.0 * COUNT(*) FILTER (WHERE activated = 1 AND has_age_discount)
        / NULLIF(COUNT(*) FILTER (WHERE activated = 1), 0)) < 25
ORDER BY pct_with_discount ASC, alias;
"""

@app.route("/api/alerts/days-in-stock-discounts", methods=["GET"])
def api_alerts_days_in_stock_discounts():
    """Returns yards lacking days in stock age discounts (< 25% of active part types have age adjustments)."""
    cols, rows = run_pg_query(DAYS_IN_STOCK_ALERTS_SQL)
    if cols is None:
        return jsonify({"success": False, "error": rows}), 400

    # Convert Decimals to floats/ints for clean JSON serialization
    serialized_rows = []
    zero_count = 0
    partial_count = 0

    for r in rows:
        pct = float(r.get("pct_with_discount") or 0.0)
        active_cnt = int(r.get("active_part_types") or 0)
        discount_cnt = int(r.get("active_with_discount") or 0)
        if pct == 0.0:
            zero_count += 1
        else:
            partial_count += 1

        serialized_rows.append({
            "alias": r.get("alias"),
            "active_part_types": active_cnt,
            "active_with_discount": discount_cnt,
            "pct_with_discount": pct
        })

    return jsonify({
        "success": True,
        "rows": serialized_rows,
        "total_yards": len(serialized_rows),
        "zero_discount_yards": zero_count,
        "partial_discount_yards": partial_count
    })


@app.route("/api/run-report/<report_key>", methods=["POST"])
def api_run_report(report_key):
    """Executes a pre-defined PostgreSQL query securely and returns JSON table data."""
    if report_key not in REPORT_QUERIES:
        return jsonify({"success": False, "error": f"Unknown report key: {report_key}"}), 404

    report = REPORT_QUERIES[report_key]
    columns, rows = run_pg_query(report["sql"])

    if columns is None:
        return jsonify({
            "success": False,
            "error": rows,  # Contains the error message from run_pg_query
            "title": report["title"]
        }), 400

    return jsonify({
        "success": True,
        "title": report["title"],
        "columns": columns,
        "rows": rows,
        "row_count": len(rows)
    })



# ---------------------------------------------------------------------------
# API Endpoints
# ---------------------------------------------------------------------------

@app.route("/api/stats")
def api_stats():
    db = get_db()
    total_users     = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    active_projects = db.execute("SELECT COUNT(*) FROM projects WHERE status = 'in_progress'").fetchone()[0]
    open_tickets    = db.execute("SELECT COUNT(*) FROM tickets WHERE status IN ('open', 'in_progress')").fetchone()[0]
    all_projects    = db.execute("SELECT COUNT(*) FROM projects").fetchone()[0]

    return jsonify({
        "total_users":          total_users,
        "total_users_change":   8.2,
        "active_projects":      active_projects,
        "active_projects_new":  3,
        "open_tickets":         open_tickets,
        "open_tickets_change":  -5.0,
        "uptime_pct":           99.9,
    })


@app.route("/api/activity")
def api_activity():
    db = get_db()
    rows = db.execute(
        "SELECT id, icon, text, actor, time_ago, type FROM activity ORDER BY id ASC"
    ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/projects", methods=["GET", "POST"])
def api_projects():
    db = get_db()
    if request.method == "POST":
        data = request.get_json() or {}
        name = data.get("name", "").strip()
        if not name:
            return jsonify({"success": False, "error": "Side Quest name is required"}), 400
        
        description = data.get("description", "").strip()
        status = data.get("status", "backlog")
        assignee = data.get("assignee", "Jamie").strip() or "Jamie"
        priority = data.get("priority", "medium")
        progress = int(data.get("progress", 0))
        due_date = data.get("due_date", "")

        cursor = db.cursor()
        cursor.execute(
            """INSERT INTO projects (name, description, progress, status, assignee, priority, due_date)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (name, description, progress, status, assignee, priority, due_date)
        )
        db.commit()
        new_id = cursor.lastrowid
        return jsonify({
            "success": True,
            "project": {
                "id": new_id,
                "name": name,
                "description": description,
                "progress": progress,
                "status": status,
                "owner": assignee,
                "priority": priority,
                "due": due_date
            }
        })

    rows = db.execute(
        "SELECT id, name, description, progress, status, assignee AS owner, priority, due_date AS due FROM projects ORDER BY id ASC"
    ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/projects/<int:project_id>/status", methods=["PUT", "POST"])
def api_update_project_status(project_id):
    db = get_db()
    data = request.get_json() or {}
    new_status = data.get("status")
    if not new_status:
        return jsonify({"success": False, "error": "Status is required"}), 400
    
    db.execute("UPDATE projects SET status = ? WHERE id = ?", (new_status, project_id))
    db.commit()
    return jsonify({"success": True})


@app.route("/api/projects/<int:project_id>", methods=["DELETE"])
def api_delete_project(project_id):
    db = get_db()
    db.execute("DELETE FROM projects WHERE id = ?", (project_id,))
    db.commit()
    return jsonify({"success": True, "message": "Side Quest deleted successfully"})




@app.route("/api/team")
def api_team():
    db = get_db()
    rows = db.execute(
        "SELECT id, name, initials, role, department, status, email, color FROM users ORDER BY id ASC"
    ).fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/team/<int:user_id>", methods=["PUT", "POST"])
def api_update_team_member(user_id):
    """Updates team member details in SQLite."""
    data = request.get_json(silent=True) or {}
    name = data.get("name", "").strip()
    role = data.get("role", "").strip()
    department = data.get("department", "").strip()
    email = data.get("email", "").strip()
    status = data.get("status", "online").strip()

    if not name:
        return jsonify({"success": False, "error": "Name cannot be empty"}), 400

    # Calculate initials automatically
    parts = name.split()
    initials = "".join([p[0].upper() for p in parts[:2]]) if parts else "U"

    db = get_db()
    db.execute(
        """
        UPDATE users 
        SET name = ?, initials = ?, role = ?, department = ?, email = ?, status = ?
        WHERE id = ?
        """,
        (name, initials, role, department, email, status, user_id)
    )
    db.commit()

    return jsonify({
        "success": True,
        "user": {
            "id": user_id,
            "name": name,
            "initials": initials,
            "role": role,
            "department": department,
            "email": email,
            "status": status
        }
    })


@app.route("/api/team/<int:user_id>", methods=["DELETE"])
def api_delete_team_member(user_id):
    """Deletes a team member from SQLite."""
    db = get_db()
    db.execute("DELETE FROM users WHERE id = ?", (user_id,))
    db.commit()
    return jsonify({"success": True, "deleted_id": user_id})




@app.route("/api/tickets")
def api_tickets():
    db = get_db()
    rows = db.execute(
        "SELECT id, subject, assignee, status, priority, created_at FROM tickets ORDER BY id DESC"
    ).fetchall()
    # Format ticket id as TK-XXXX
    result = []
    for r in rows:
        d = dict(r)
        d["id"] = f"TK-{2035 + d['id']}"
        result.append(d)
    return jsonify(result)


@app.route("/api/weekly-activity")
def api_weekly_activity():
    # Static weekly stats (could be derived from activity table in a real app)
    return jsonify([
        {"day": "Mon", "value": 68},
        {"day": "Tue", "value": 85},
        {"day": "Wed", "value": 92},
        {"day": "Thu", "value": 74},
        {"day": "Fri", "value": 88},
        {"day": "Sat", "value": 41},
        {"day": "Sun", "value": 29},
    ])


# ---------------------------------------------------------------------------
# Entry Point
# ---------------------------------------------------------------------------

@app.before_request
def _ensure_background_monitors():
    is_reloader_parent = app.debug and os.environ.get("WERKZEUG_RUN_MAIN") != "true"
    if not is_reloader_parent:
        start_aiai_monitor(DB_PATH)


if __name__ == "__main__":
    init_db()
    if os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        start_aiai_monitor(DB_PATH)
    app.run(host="0.0.0.0", port=5000, debug=True)
