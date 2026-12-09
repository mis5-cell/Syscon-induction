"""Syscon Wires self-paced induction: serves the course and records who finished what.

Joiners need no account: they register with name, employee code and a 4-digit PIN.
HR opens /hr with the HR_PASSWORD set in the environment.

Database: PostgreSQL when DATABASE_URL is set (Render + a free Neon database),
otherwise a local SQLite file (for testing on the laptop).
"""
import csv
import hmac
import io
import os
import secrets
import time
from datetime import datetime, timezone

from flask import Flask, Response, abort, jsonify, request, send_from_directory, session
from sqlalchemy import create_engine, event, text
from werkzeug.security import check_password_hash, generate_password_hash

TOTAL_MODULES = 21
MAX_TRIES = 8            # wrong PINs before a short lock
LOCK_SECONDS = 15 * 60

HERE = os.path.dirname(os.path.abspath(__file__))

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS joiners(
         code TEXT PRIMARY KEY,
         name TEXT NOT NULL,
         pin_hash TEXT NOT NULL,
         token_hash TEXT,
         started TEXT NOT NULL,
         updated TEXT NOT NULL,
         completed_at TEXT,
         fails INTEGER NOT NULL DEFAULT 0,
         locked_until DOUBLE PRECISION NOT NULL DEFAULT 0
       )""",
    """CREATE TABLE IF NOT EXISTS progress(
         code TEXT NOT NULL REFERENCES joiners(code),
         module INTEGER NOT NULL,
         done_at TEXT NOT NULL,
         PRIMARY KEY(code, module)
       )""",
]


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def make_engine(url=None):
    url = url or os.environ.get("DATABASE_URL") or "sqlite:///" + os.path.join(HERE, "induction.db")
    if url.startswith("postgres://"):
        url = "postgresql+psycopg2://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg2://" + url[len("postgresql://"):]
    eng = create_engine(url, pool_pre_ping=True, pool_recycle=300)
    if url.startswith("sqlite"):
        @event.listens_for(eng, "connect")
        def _fk(dbapi_con, _):
            dbapi_con.execute("PRAGMA journal_mode=WAL")
    return eng


def create_app(db_url=None):
    app = Flask(__name__, static_folder=None)
    app.config["HR_PASSWORD"] = os.environ.get("HR_PASSWORD", "")
    app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = bool(os.environ.get("RENDER"))
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
    engine = make_engine(db_url)
    app.config["ENGINE"] = engine

    with engine.begin() as con:
        for stmt in SCHEMA:
            con.execute(text(stmt))

    # ---------- helpers ----------
    def clean_code(v):
        return "".join(ch for ch in str(v or "").upper().strip() if ch.isalnum() or ch in "-_/")[:20]

    def state(con, code):
        r = con.execute(text("SELECT * FROM joiners WHERE code=:c"), {"c": code}).mappings().one()
        done = {str(p["module"]): p["done_at"] for p in con.execute(
            text("SELECT module, done_at FROM progress WHERE code=:c"), {"c": code}).mappings()}
        return {"name": r["name"], "code": r["code"], "done": done,
                "started": r["started"], "completedAt": r["completed_at"] or ""}

    def new_token(con, code):
        tok = secrets.token_urlsafe(32)
        con.execute(text("UPDATE joiners SET token_hash=:h WHERE code=:c"),
                    {"h": generate_password_hash(tok), "c": code})
        return f"{code}.{tok}"

    def joiner_from_token(con, token):
        code, _, tok = str(token or "").partition(".")
        r = con.execute(text("SELECT token_hash FROM joiners WHERE code=:c"), {"c": code}).mappings().first()
        if not r or not r["token_hash"] or not tok or not check_password_hash(r["token_hash"], tok):
            return None
        return code

    def body():
        d = request.get_json(silent=True)
        return d if isinstance(d, dict) else {}

    # ---------- course ----------
    @app.get("/")
    def home():
        return send_from_directory(HERE, "index.html")

    @app.get("/healthz")
    def healthz():
        with engine.connect() as con:
            con.execute(text("SELECT 1"))
        return "ok"

    # ---------- joiner API ----------
    @app.post("/api/register")
    def register():
        d = body()
        name = str(d.get("name", "")).strip()[:80]
        code = clean_code(d.get("code"))
        pin = str(d.get("pin", ""))
        if not name or not code:
            return jsonify(error="Please enter your name and employee code."), 400
        if not (pin.isdigit() and len(pin) == 4):
            return jsonify(error="Choose a 4-digit PIN."), 400
        with engine.begin() as con:
            if con.execute(text("SELECT 1 FROM joiners WHERE code=:c"), {"c": code}).first():
                return jsonify(error="This employee code is already registered. Use 'Resume' with your PIN."), 409
            t = now()
            con.execute(text("INSERT INTO joiners(code,name,pin_hash,started,updated) "
                             "VALUES(:c,:n,:p,:t,:t)"),
                        {"c": code, "n": name, "p": generate_password_hash(pin), "t": t})
            token = new_token(con, code)
            return jsonify(token=token, **state(con, code))

    @app.post("/api/resume")
    def resume():
        d = body()
        code = clean_code(d.get("code"))
        pin = str(d.get("pin", ""))
        bad = (jsonify(error="Employee code or PIN is wrong."), 401)
        with engine.begin() as con:
            r = con.execute(text("SELECT * FROM joiners WHERE code=:c"), {"c": code}).mappings().first()
            if not r:
                return bad
            if r["locked_until"] > time.time():
                return jsonify(error="Too many wrong PINs. Try again in 15 minutes or ask HR."), 429
            if not check_password_hash(r["pin_hash"], pin):
                fails = r["fails"] + 1
                lock = time.time() + LOCK_SECONDS if fails >= MAX_TRIES else 0
                con.execute(text("UPDATE joiners SET fails=:f, locked_until=:l WHERE code=:c"),
                            {"f": 0 if lock else fails, "l": lock, "c": code})
                return bad
            con.execute(text("UPDATE joiners SET fails=0, locked_until=0 WHERE code=:c"), {"c": code})
            token = new_token(con, code)
            return jsonify(token=token, **state(con, code))

    @app.post("/api/progress")
    def progress():
        d = body()
        with engine.begin() as con:
            code = joiner_from_token(con, d.get("token"))
            if not code:
                return jsonify(error="Session expired. Please resume with your PIN."), 401
            mods = d.get("modules", [])
            if not isinstance(mods, list):
                return jsonify(error="Bad request."), 400
            t = now()
            for m in mods:
                if isinstance(m, int) and not isinstance(m, bool) and 1 <= m <= TOTAL_MODULES:
                    con.execute(text("INSERT INTO progress(code,module,done_at) VALUES(:c,:m,:t) "
                                     "ON CONFLICT (code,module) DO NOTHING"), {"c": code, "m": m, "t": t})
            n = con.execute(text("SELECT COUNT(*) FROM progress WHERE code=:c"), {"c": code}).scalar()
            con.execute(text("UPDATE joiners SET updated=:t, "
                             "completed_at=COALESCE(completed_at, :done) WHERE code=:c"),
                        {"t": t, "done": t if n >= TOTAL_MODULES else None, "c": code})
            return jsonify(**state(con, code))

    # ---------- HR ----------
    def rows():
        with engine.connect() as con:
            return [dict(r) for r in con.execute(text(
                """SELECT j.code, j.name, j.started, j.updated, j.completed_at,
                          (SELECT COUNT(*) FROM progress p WHERE p.code=j.code) AS count
                   FROM joiners j ORDER BY j.updated DESC""")).mappings()]

    @app.get("/hr")
    def hr_page():
        return send_from_directory(HERE, "hr.html")

    @app.post("/hr/login")
    def hr_login():
        pw = app.config["HR_PASSWORD"]
        if not pw:
            return jsonify(error="HR access is not set up (HR_PASSWORD is missing)."), 503
        given = str(body().get("password", ""))
        time.sleep(0.5)  # slow down guessing
        if hmac.compare_digest(given.encode(), pw.encode()):
            session["hr"] = True
            return jsonify(ok=True)
        return jsonify(error="Wrong password."), 401

    @app.post("/hr/logout")
    def hr_logout():
        session.pop("hr", None)
        return jsonify(ok=True)

    @app.get("/api/hr/rows")
    def hr_rows():
        if not session.get("hr"):
            return jsonify(error="login"), 401
        return jsonify(total=TOTAL_MODULES, rows=rows())

    @app.get("/hr/export.csv")
    def hr_csv():
        if not session.get("hr"):
            abort(401)
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["Employee code", "Name", "Modules done", "Started", "Last activity", "Completed"])
        for r in rows():
            name = r["name"]
            if name[:1] in "=+-@":  # stop Excel running a typed-in name as a formula
                name = "'" + name
            w.writerow([r["code"], name, r["count"], r["started"], r["updated"], r["completed_at"] or ""])
        return Response(out.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=induction_progress.csv"})

    @app.after_request
    def headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "same-origin"
        if request.path.startswith(("/api", "/hr")):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5004)), debug=False)
