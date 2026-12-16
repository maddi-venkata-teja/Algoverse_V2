import csv
import hmac
import io
import json
import os
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta
from functools import wraps

import requests
from authlib.integrations.base_client.errors import OAuthError
from authlib.integrations.flask_client import OAuth
from bson import ObjectId
from bson.errors import InvalidId
from dotenv import load_dotenv
from flask import (Flask, Response, abort, flash, g, jsonify, redirect,
                   render_template, request, session, url_for)
from pymongo import ASCENDING, MongoClient
from pymongo.errors import DuplicateKeyError, PyMongoError
from werkzeug.middleware.proxy_fix import ProxyFix

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # correct https URLs behind Render
_secret = os.getenv("FLASK_SECRET_KEY")
if not _secret:
    print("WARNING: FLASK_SECRET_KEY not set - using a random key, sessions reset on every restart.")
    _secret = secrets.token_hex(32)
app.secret_key = _secret
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.getenv("COOKIE_SECURE", "0") == "1"  # set to 1 in production (https)
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)

# ---- MongoDB ---------------------------------------------------------------
# Same MongoDB as your Node backend is fine: this app only uses its own two collections
# (pyq_users, pyq_progress), so it never touches the Node backend's `users` collection.
MONGO_URI = os.getenv("MONGO_URI", "mongodb://127.0.0.1:27017/algoverse")
mongo_client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=8000)
try:
    mongo_db = mongo_client.get_default_database()  # database name taken from the URI (.../algoverse)
except Exception:
    mongo_db = mongo_client[os.getenv("MONGO_DB_NAME", "algoverse")]
users_col = mongo_db["pyq_users"]
progress_col = mongo_db["pyq_progress"]

oauth = OAuth(app)

ADMIN_EMAILS = [e.strip().lower() for e in os.getenv("ADMIN_EMAILS", "").split(",") if e.strip()]
ALLOWED_EMAIL_DOMAIN = os.getenv("ALLOWED_EMAIL_DOMAIN", "").strip().lower().lstrip("@")  # optional, e.g. college.edu
AUTO_SYNC_MINUTES = int(os.getenv("AUTO_SYNC_MINUTES", "15"))  # 0 disables background sync
# 0 (default): linking only needs the LeetCode username. 1: user must also put their code in their LeetCode profile.
REQUIRE_PROFILE_CODE = os.getenv("REQUIRE_PROFILE_CODE", "0") == "1"
FRONTEND_URL = os.getenv("FRONTEND_URL", "").rstrip("/")  # AlgoVerse site, used for the "AlgoVerse" link in the top bar
LC_RECENT_LIMIT = int(os.getenv("LC_RECENT_LIMIT", "20"))      # LeetCode only exposes the latest ~20 AC submissions publicly

google = oauth.register(
    name="google",
    client_id=os.getenv("GOOGLE_CLIENT_ID"),
    client_secret=os.getenv("GOOGLE_CLIENT_SECRET"),
    server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
    client_kwargs={"scope": "openid email profile"},
)


# ----------------------------------------------------------------------------
# Problem list (the prelisted 117 questions)
# ----------------------------------------------------------------------------
# Three entries in the JSON point at GeeksforGeeks and one has a malformed LeetCode link,
# so they cannot be auto-verified from the link alone. These ids are mapped to the closest
# real LeetCode problem. id 97 (Matrix Chain Multiplication) has no LeetCode equivalent:
# it can only be self-marked.
LC_SLUG_OVERRIDES = {
    69: "rotting-oranges",
    94: "word-break",
    107: "course-schedule",
}

_SLUG_RE = re.compile(r"leetcode\.com/problems/([a-z0-9-]+)")


def _load_problems():
    path = None
    for p in (os.path.join(BASE_DIR, "questions", "hr_questions.json"),
              os.path.join(BASE_DIR, "hr_questions.json")):
        if os.path.exists(p):
            path = p
            break
    if not path:
        raise RuntimeError("questions/hr_questions.json not found")
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    items = data["data"] if isinstance(data, dict) else data
    for q in items:
        m = _SLUG_RE.search(q.get("link", "") or "")
        q["slug"] = LC_SLUG_OVERRIDES.get(q["id"]) or (m.group(1) if m else None)
    return items


PROBLEMS = _load_problems()
PROBLEM_BY_ID = {q["id"]: q for q in PROBLEMS}
# The list contains the same LeetCode problem under several ids (e.g. Two Sum is #1 and #111),
# so one slug can map to several ids and a single accepted submission verifies all of them.
SLUG_TO_IDS = {}
for _q in PROBLEMS:
    if _q["slug"]:
        SLUG_TO_IDS.setdefault(_q["slug"], []).append(_q["id"])
TARGET_PROBLEMS = len(PROBLEMS)  # 117
VERIFIABLE_IDS = {q["id"] for q in PROBLEMS if q["slug"]}


# ----------------------------------------------------------------------------
# MongoDB "models"
#   pyq_users:    one document per Google account
#   pyq_progress: one document per (user, problem) the user ticked and/or LeetCode confirmed
# ----------------------------------------------------------------------------
USER_DEFAULTS = {"total_solved": 0, "easy_solved": 0, "medium_solved": 0, "hard_solved": 0,
                 "is_leetcode_verified": False}


class User:
    """Thin wrapper so templates/routes can use user.email, user.name ... like before."""

    def __init__(self, doc):
        self._d = doc

    @property
    def oid(self):
        return self._d["_id"]

    @property
    def id(self):
        return str(self._d["_id"])

    @property
    def is_admin(self):
        return (self._d.get("email") or "").lower() in ADMIN_EMAILS

    def __getattr__(self, name):  # only called for names not found normally
        if name.startswith("_"):
            raise AttributeError(name)
        return self._d.get(name, USER_DEFAULTS.get(name))

    def update(self, **fields):
        users_col.update_one({"_id": self.oid}, {"$set": fields})
        self._d.update(fields)


def get_user(user_id):
    try:
        doc = users_col.find_one({"_id": ObjectId(str(user_id))})
    except (InvalidId, TypeError):
        return None
    return User(doc) if doc else None


def ensure_indexes():
    try:
        users_col.create_index("google_sub", unique=True)
        users_col.create_index("email", unique=True)
        # one LeetCode username per account (users without a username are ignored by the index)
        users_col.create_index("leetcode_username", unique=True,
                               partialFilterExpression={"leetcode_username": {"$type": "string"}})
        progress_col.create_index([("user_id", ASCENDING), ("problem_id", ASCENDING)], unique=True)
    except Exception as e:  # e.g. database not reachable yet; the app still starts
        print("WARNING: could not create MongoDB indexes:", e)


ensure_indexes()


# ----------------------------------------------------------------------------
# Stats helpers
# ----------------------------------------------------------------------------
def user_stats(rows):
    verified = {r["problem_id"] for r in rows if r.get("verified")}
    claimed = {r["problem_id"] for r in rows if r.get("self_marked") and not r.get("verified")}
    unverifiable_ok = {pid for pid in claimed if pid not in VERIFIABLE_IDS}
    completed = VERIFIABLE_IDS <= verified and (set(PROBLEM_BY_ID) - VERIFIABLE_IDS) <= unverifiable_ok
    return {"verified": len(verified), "claimed": len(claimed), "completed": completed}


def compute_streak(rows):
    days = set()
    for r in rows:
        ts = r.get("verified_at") or r.get("marked_at")
        if ts:
            days.add(ts.date())
    d = datetime.utcnow().date()
    if d not in days:
        d -= timedelta(days=1)
    streak = 0
    while d in days:
        streak += 1
        d -= timedelta(days=1)
    return streak


# ----------------------------------------------------------------------------
# LeetCode
# ----------------------------------------------------------------------------
class LeetCodeUnavailable(Exception):
    pass


LC_QUERY = """
query getUserProfile($username: String!) {
  matchedUser(username: $username) {
    username
    githubUrl
    linkedinUrl
    twitterUrl
    profile { aboutMe realName websites company school }
    submitStats { acSubmissionNum { difficulty count } }
  }
}
"""

LC_RECENT_QUERY = """
query recentAcSubmissions($username: String!, $limit: Int!) {
  recentAcSubmissionList(username: $username, limit: $limit) {
    id
    title
    titleSlug
    timestamp
  }
}
"""

_LC_HEADERS = {
    "Content-Type": "application/json",
    "Referer": "https://leetcode.com",
    "Origin": "https://leetcode.com",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36",
}


def _gql(query, variables):
    try:
        res = requests.post("https://leetcode.com/graphql", json={"query": query, "variables": variables},
                            headers=_LC_HEADERS, timeout=10)
        res.raise_for_status()
        return res.json() or {}
    except (requests.RequestException, ValueError) as e:
        raise LeetCodeUnavailable(str(e))


def _profile_text(matched):
    """All public free-text profile fields joined together (used only when REQUIRE_PROFILE_CODE=1)."""
    p = matched.get("profile") or {}
    parts = [p.get("aboutMe"), p.get("realName"), p.get("company"), p.get("school"),
             matched.get("githubUrl"), matched.get("linkedinUrl"), matched.get("twitterUrl")]
    parts += p.get("websites") or []
    return " ".join(str(x) for x in parts if x)


def fetch_leetcode_data(username):
    """Returns a dict, or None if the username does not exist. Raises LeetCodeUnavailable on network errors."""
    data = _gql(LC_QUERY, {"username": username}).get("data") or {}
    matched = data.get("matchedUser")
    if not matched:
        return None
    stats = {i["difficulty"]: i["count"] for i in matched["submitStats"]["acSubmissionNum"]}

    recent, recent_error = [], None
    try:
        r = _gql(LC_RECENT_QUERY, {"username": username, "limit": LC_RECENT_LIMIT})
        recent = (r.get("data") or {}).get("recentAcSubmissionList") or []
        if r.get("errors") and not recent:
            recent_error = str(r["errors"][0].get("message", r["errors"][0]))[:200]
    except LeetCodeUnavailable as e:
        recent_error = str(e)[:200]
    return {
        "about_me": _profile_text(matched),
        "total": stats.get("All", 0),
        "easy": stats.get("Easy", 0),
        "medium": stats.get("Medium", 0),
        "hard": stats.get("Hard", 0),
        "recent": recent,
        "recent_error": recent_error,
    }


def apply_leetcode_data(user, lc):
    """Store LeetCode counters and mark any of the 117 problems found in recent accepted submissions.
    Verified rows are never removed, so progress accumulates across syncs."""
    user.update(total_solved=lc["total"], easy_solved=lc["easy"], medium_solved=lc["medium"],
                hard_solved=lc["hard"], last_synced=datetime.utcnow())

    existing = {r["problem_id"]: r for r in progress_col.find({"user_id": user.oid})}
    newly = 0
    matched = 0
    for sub in lc["recent"]:
        pids = SLUG_TO_IDS.get(sub.get("titleSlug"), [])
        if pids:
            matched += 1
        try:
            when = datetime.utcfromtimestamp(int(sub["timestamp"]))
        except (KeyError, TypeError, ValueError):
            when = datetime.utcnow()
        for pid in pids:
            row = existing.get(pid)
            key = {"user_id": user.oid, "problem_id": pid}
            if row is None:
                progress_col.update_one(key, {"$set": {"verified": True, "verified_at": when},
                                              "$setOnInsert": {"self_marked": False, "marked_at": None}}, upsert=True)
                existing[pid] = {**key, "verified": True, "verified_at": when}
                newly += 1
            elif not row.get("verified"):
                progress_col.update_one(key, {"$set": {"verified": True, "verified_at": when}})
                row.update(verified=True, verified_at=when)
                newly += 1
            elif row.get("verified_at") is None or when < row["verified_at"]:
                progress_col.update_one(key, {"$set": {"verified_at": when}})
                row["verified_at"] = when
    user.sync_info = (len(lc["recent"]), matched, lc.get("recent_error"))  # (accepted submissions LeetCode returned, how many are in our list)
    return newly


def sync_user(user):
    """Returns the number of newly verified problems, or None if LeetCode could not be reached."""
    if not user.leetcode_username:
        return None
    try:
        lc = fetch_leetcode_data(user.leetcode_username)
    except LeetCodeUnavailable:
        return None
    if lc is None:
        return None
    return apply_leetcode_data(user, lc)


_sync_lock = threading.Lock()


def sync_all_users(admin_email=None):
    """admin_email=None syncs everybody (background job); otherwise only that admin's students."""
    if not _sync_lock.acquire(blocking=False):
        return False
    try:
        with app.app_context():
            flt = {"is_leetcode_verified": True}
            if admin_email:
                flt["admin_email"] = admin_email
            for doc in list(users_col.find(flt)):
                sync_user(User(doc))
                time.sleep(0.5)  # be polite to LeetCode
    finally:
        _sync_lock.release()
    return True


def start_auto_sync():
    if AUTO_SYNC_MINUTES <= 0:
        return

    def loop():
        while True:
            time.sleep(AUTO_SYNC_MINUTES * 60)
            try:
                sync_all_users()
            except Exception as e:  # never let the thread die
                print("auto-sync error:", e)

    threading.Thread(target=loop, daemon=True, name="lc-auto-sync").start()


@app.cli.command("sync-all")
def cli_sync_all():
    """flask --app app sync-all   (handy for cron if you run several workers)"""
    sync_all_users()
    print("done")


# ----------------------------------------------------------------------------
# Request plumbing: current user, CSRF, decorators
# ----------------------------------------------------------------------------
def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(16)
    return session["_csrf"]


@app.before_request
def load_user_and_check_csrf():
    g.user = None
    uid = session.get("user_id")
    if uid:
        g.user = get_user(uid)
        if not g.user:
            session.pop("user_id", None)
    if request.method == "POST":
        sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token") or ""
        expected = session.get("_csrf", "")
        if not sent or not expected or not hmac.compare_digest(sent, expected):
            abort(400, "Invalid or missing CSRF token. Reload the page and try again.")


@app.context_processor
def inject_globals():
    return {"csrf_token": csrf_token, "current_user": g.get("user"), "target_total": TARGET_PROBLEMS,
            "require_code": REQUIRE_PROFILE_CODE, "home_url": FRONTEND_URL}


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not g.user:
            return redirect(url_for("login"))
        if not g.user.is_admin and not (g.user.is_leetcode_verified and g.user.admin_email):
            return redirect(url_for("link_leetcode"))
        return f(*args, **kwargs)
    return decorated


def my_student_or_404(user_id):
    """Admins can only see/change students who entered THEIR email as admin email."""
    u = get_user(user_id)
    if not u or u.is_admin or (u.admin_email or "") != g.user.email.lower():
        abort(404)
    return u


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not g.user:
            return redirect(url_for("login"))
        if not g.user.is_admin:
            abort(403)
        return f(*args, **kwargs)
    return decorated


# ----------------------------------------------------------------------------
# Auth routes
# ----------------------------------------------------------------------------
@app.route("/login")
def login():
    if g.user:
        return redirect(url_for("admin_dashboard") if g.user.is_admin else url_for("index"))
    return render_template("login.html")


@app.route("/login/google")
def login_google():
    redirect_uri = os.getenv("OAUTH_REDIRECT_URI") or url_for("auth_callback", _external=True)
    return google.authorize_redirect(redirect_uri, prompt="select_account")


@app.route("/auth/callback")
def auth_callback():
    try:
        token = google.authorize_access_token()
    except OAuthError as e:
        flash(f"Google sign-in failed: {e.description or e.error}", "danger")
        return redirect(url_for("login"))
    info = token.get("userinfo")
    if not info or not info.get("email"):
        flash("Could not read your Google profile.", "danger")
        return redirect(url_for("login"))
    if info.get("email_verified") is False:
        flash("Your Google email is not verified.", "danger")
        return redirect(url_for("login"))
    email = info["email"].lower()
    if ALLOWED_EMAIL_DOMAIN and not email.endswith("@" + ALLOWED_EMAIL_DOMAIN):
        flash(f"Please sign in with your @{ALLOWED_EMAIL_DOMAIN} account.", "danger")
        return redirect(url_for("login"))

    name = info.get("name") or email.split("@")[0]
    doc = users_col.find_one({"google_sub": info["sub"]}) or users_col.find_one({"email": email})
    if doc is None:
        doc = {"google_sub": info["sub"], "email": email, "name": name, "leetcode_username": None,
               "verification_code": f"LC-{uuid.uuid4().hex[:8].upper()}", "is_leetcode_verified": False,
               "total_solved": 0, "easy_solved": 0, "medium_solved": 0, "hard_solved": 0,
               "last_synced": datetime.utcnow()}
        try:
            doc["_id"] = users_col.insert_one(doc).inserted_id
        except DuplicateKeyError:  # two sign-ins at the same moment
            doc = users_col.find_one({"google_sub": info["sub"]}) or users_col.find_one({"email": email})
    user = User(doc)
    fields = {"google_sub": info["sub"], "name": info.get("name") or user.name or name}
    if not user.verification_code:
        fields["verification_code"] = f"LC-{uuid.uuid4().hex[:8].upper()}"
    user.update(**fields)

    session.clear()  # new session on login
    session.permanent = True
    session["user_id"] = user.id

    if user.is_admin:  # admins go straight to the admin page, never asked to link LeetCode
        return redirect(url_for("admin_dashboard"))
    if user.is_leetcode_verified:
        sync_user(user)  # refresh progress on every login (silently ignored if LeetCode is down)
        return redirect(url_for("index"))
    return redirect(url_for("link_leetcode"))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/link-leetcode", methods=["GET", "POST"])
def link_leetcode():
    if not g.user:
        return redirect(url_for("login"))
    user = g.user
    if request.method == "POST":
        lc_username = request.form.get("leetcode_username", "").strip()
        admin_email = request.form.get("admin_email", "").strip().lower()
        if not user.is_admin and admin_email not in ADMIN_EMAILS:
            flash("Enter the email of your admin (the person who will track your progress). "
                  "That email is not a registered admin.", "danger")
            return render_template("link_leetcode.html", user=user)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", lc_username):
            flash("Enter just your LeetCode username (letters, digits, - and _).", "danger")
            return render_template("link_leetcode.html", user=user)
        clash = users_col.find_one({"leetcode_username": re.compile("^" + re.escape(lc_username) + "$", re.I),
                                    "_id": {"$ne": user.oid}})
        if clash:
            flash("This LeetCode account is already linked to another Google account.", "danger")
            return render_template("link_leetcode.html", user=user)
        try:
            lc = fetch_leetcode_data(lc_username)
        except LeetCodeUnavailable:
            flash("Could not reach LeetCode right now. Try again in a minute.", "warning")
            return render_template("link_leetcode.html", user=user)
        if lc is None:
            flash("LeetCode username not found.", "danger")
        elif REQUIRE_PROFILE_CODE and user.verification_code.lower() not in lc["about_me"].lower():
            flash(f"Code {user.verification_code} was not found on your public LeetCode profile. "
                  "Put it in ReadMe or Display Name, click Save, then verify again.", "warning")
        else:
            try:
                user.update(leetcode_username=lc_username, is_leetcode_verified=True,
                            **({} if user.is_admin else {"admin_email": admin_email}))
            except DuplicateKeyError:
                flash("This LeetCode account is already linked to another Google account.", "danger")
                return render_template("link_leetcode.html", user=user)
            newly = apply_leetcode_data(user, lc)
            flash(f"LeetCode account linked. {newly} of your recent accepted submissions matched the list.", "success")
            return redirect(url_for("index"))
    return render_template("link_leetcode.html", user=user)


@app.route("/sync-my-stats", methods=["POST"])
@login_required
def sync_my_stats():
    if not g.user.is_leetcode_verified:
        return redirect(url_for("link_leetcode"))
    newly = sync_user(g.user)
    if newly is None:
        flash("Could not sync with LeetCode right now.", "warning")
    else:
        fetched, matched, err = getattr(g.user, "sync_info", (0, 0, None))
        flash(f"LeetCode returned {fetched} recent accepted submissions; {matched} are problems from your list; "
              f"{newly} newly verified." + (f" LeetCode error: {err}" if err else ""),
              "success" if fetched else "warning")
    return redirect(url_for("pyq"))


# ----------------------------------------------------------------------------
# Tracker pages (same behaviour/display as before, but progress is now stored per user in the DB)
# ----------------------------------------------------------------------------
def annotate(questions, user):
    rows = {r["problem_id"]: r for r in progress_col.find({"user_id": user.oid})}
    out = []
    for q in questions:
        q = dict(q)
        r = rows.get(q["id"])
        q["verified"] = bool(r and r.get("verified"))
        q["solved"] = bool(r and (r.get("verified") or r.get("self_marked")))
        out.append(q)
    return out, rows


def group_by_topic(questions):
    topics = {}
    for q in questions:
        t = str(q.get("topic", "Arrays")).strip()
        entry = topics.setdefault(t, {"questions": [], "top_companies": []})
        entry["questions"].append(q)
        for comp in q.get("companies", []) or []:
            c = str(comp).strip()
            if c not in entry["top_companies"] and len(entry["top_companies"]) < 3:
                entry["top_companies"].append(c)
    return topics


@app.route("/")
def index():
    return redirect(url_for("pyq"))


@app.route("/pyq")
@login_required
def pyq():
    # auto-refresh from LeetCode when the last sync is older than 5 minutes
    if g.user.is_leetcode_verified and (not g.user.last_synced or
                                        datetime.utcnow() - g.user.last_synced > timedelta(minutes=5)):
        sync_user(g.user)
    questions, rows = annotate(PROBLEMS, g.user)
    topics = group_by_topic(questions)

    patterns = {}
    for q in questions:
        names = q.get("patterns") or ["General Patterns"]
        for p in names:
            patterns.setdefault(str(p).strip(), {"questions": []})["questions"].append(q)

    return render_template("PYQ.html", topics=topics, patterns=patterns,
                           streak_count=compute_streak(rows.values()),
                           total_q_count=len(questions))


@app.route("/pyq/must-solve")
@login_required
def pyq_must_solve():
    questions, rows = annotate(PROBLEMS, g.user)
    must = [q for q in questions if q.get("mustSolve") is True or str(q.get("type")).lower() == "must-do"]
    return render_template("must.html", topics=group_by_topic(must),
                           streak_count=compute_streak(rows.values()))


@app.route("/pyq/most-repeated")
@login_required
def pyq_most_repeated():
    questions, rows = annotate(PROBLEMS, g.user)
    rep = [q for q in questions if int(q.get("repeated", 1)) > 2]
    rep.sort(key=lambda x: int(x.get("repeated", 1)), reverse=True)
    return render_template("repeated.html", topics=group_by_topic(rep),
                           streak_count=compute_streak(rows.values()))


@app.route("/api/update-pyq-status", methods=["POST"])
@login_required
def update_pyq_status():
    data = request.get_json(silent=True) or {}
    try:
        pid = int(data.get("id"))
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "bad id"}), 400
    if pid not in PROBLEM_BY_ID:
        return jsonify({"status": "error", "message": "unknown problem"}), 404

    key = {"user_id": g.user.oid, "problem_id": pid}
    row = progress_col.find_one(key)
    if data.get("solved"):
        progress_col.update_one(key, {"$setOnInsert": {"self_marked": False, "marked_at": None,
                                                       "verified": False, "verified_at": None}}, upsert=True)
        progress_col.update_one({**key, "self_marked": {"$ne": True}},
                                {"$set": {"self_marked": True, "marked_at": datetime.utcnow()}})
    elif row:
        if row.get("verified"):  # LeetCode-confirmed solves cannot be un-ticked
            return jsonify({"status": "locked", "message": "Verified on LeetCode"}), 409
        progress_col.delete_one(key)
    return jsonify({"status": "success"})


@app.route("/papers")
@login_required
def papers():
    """Your newer 'PYQ_VAULT' question-paper archive page (kept from the second zip)."""
    return render_template("papers.html", pyqs=[])


# ----------------------------------------------------------------------------
# Admin
# ----------------------------------------------------------------------------
def all_user_rows():
    """Only the students who entered the signed-in admin's email as their admin email."""
    students = list(users_col.find({"admin_email": g.user.email.lower()}))
    by_user = {}
    for r in progress_col.find({"user_id": {"$in": [s["_id"] for s in students]}}):
        by_user.setdefault(r["user_id"], []).append(r)
    data = []
    for doc in students:
        u = User(doc)
        data.append({"user": u, **user_stats(by_user.get(u.oid, []))})
    data.sort(key=lambda d: (-d["verified"], -d["claimed"], d["user"].name or ""))
    return data


@app.route("/admin")
@admin_required
def admin_dashboard():
    data = all_user_rows()
    return render_template(
        "admin.html",
        data=data,
        total_users=len(data),
        linked_count=sum(1 for d in data if d["user"].is_leetcode_verified),
        completed_count=sum(1 for d in data if d["completed"]),
        target=TARGET_PROBLEMS,
        syncing=_sync_lock.locked(),
    )


@app.route("/admin/user/<user_id>")
@admin_required
def admin_user(user_id):
    user = my_student_or_404(user_id)
    rows = {r["problem_id"]: r for r in progress_col.find({"user_id": user.oid})}
    stats = user_stats(list(rows.values()))
    items = []
    for q in PROBLEMS:
        r = rows.get(q["id"])
        if r and r.get("verified"):
            status, when = "verified", r.get("verified_at")
        elif r and r.get("self_marked"):
            status, when = "claimed", r.get("marked_at")
        else:
            status, when = "none", None
        items.append({"q": q, "status": status, "when": when})
    return render_template("admin_user.html", u=user, stats=stats, items=items, target=TARGET_PROBLEMS)


@app.route("/admin/sync-all", methods=["POST"])
@admin_required
def admin_sync_all():
    if _sync_lock.locked():
        flash("A sync is already running.", "warning")
    else:
        threading.Thread(target=sync_all_users, args=(g.user.email.lower(),), daemon=True).start()
        flash("Sync started in the background. Refresh in a minute to see updated numbers.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/user/<user_id>/sync", methods=["POST"])
@admin_required
def admin_sync_user(user_id):
    user = my_student_or_404(user_id)
    newly = sync_user(user)
    flash("Could not sync this user." if newly is None else f"Synced: {newly} newly verified.",
          "warning" if newly is None else "success")
    return redirect(url_for("admin_user", user_id=user_id))


def _delete_users(ids):
    deleted = 0
    for uid in ids:
        u = get_user(uid)
        if (not u or u.id == g.user.id or u.is_admin
                or (u.admin_email or "") != g.user.email.lower()):  # only your own students
            continue
        progress_col.delete_many({"user_id": u.oid})
        users_col.delete_one({"_id": u.oid})
        deleted += 1
    return deleted


@app.route("/admin/delete-users", methods=["POST"])
@admin_required
def admin_delete_users():
    ids = request.form.getlist("ids")
    if not ids:
        flash("Select at least one user to delete.", "warning")
    else:
        n = _delete_users(ids)
        flash(f"Deleted {n} account(s).", "success" if n else "warning")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/user/<user_id>/delete", methods=["POST"])
@admin_required
def admin_delete_user(user_id):
    n = _delete_users([user_id])
    flash("Account deleted." if n else "That account cannot be deleted.", "success" if n else "warning")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/export.csv")
@admin_required
def admin_export():
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["name", "email", "leetcode_username", "leetcode_linked", "verified_of_%d" % TARGET_PROBLEMS,
                "self_marked_only", "completed", "lc_total", "lc_easy", "lc_medium", "lc_hard", "last_synced_utc"])
    for d in all_user_rows():
        u = d["user"]
        w.writerow([u.name, u.email, u.leetcode_username or "", "yes" if u.is_leetcode_verified else "no",
                    d["verified"], d["claimed"], "yes" if d["completed"] else "no", u.total_solved,
                    u.easy_solved, u.medium_solved, u.hard_solved,
                    u.last_synced.strftime("%Y-%m-%d %H:%M") if u.last_synced else ""])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=leetcode_progress.csv"})


@app.errorhandler(PyMongoError)
def mongo_down(e):
    return ("Database unavailable. Check MONGO_URI in the .env / environment settings and that MongoDB is running.", 503)


if __name__ == "__main__":
    debug = os.getenv("FLASK_DEBUG", "1") == "1"
    if not debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        start_auto_sync()  # only once, not in the reloader's parent process
    app.run(debug=debug, port=int(os.getenv("PORT", "5001")))  # 5001: the Node backend uses 5000
