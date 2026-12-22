"""
GOAT PRO — ताला (login)

One owner, one password. It is read from the environment variable APP_PASSWORD, which only the
owner sets in Render > Environment (never in the repo, never in a chat).

  * APP_PASSWORD set: every page and API needs a login. Open to all: /health, /login and
    /api/report (counts and results of the virtual accounts, no market prices).
  * APP_PASSWORD not set (or under 8 characters): pages can be read, but nothing can be started
    or changed, and the page says that the lock is missing.

The login lives in a signed cookie for 30 days. Changing the password logs everyone out.
"""

import hashlib
import hmac
import html
import os
import threading
import time
from urllib.parse import parse_qs

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

COOKIE = "goat_login"
DAYS = 30
MIN_LEN = 8
OPEN = {"/health", "/login", "/api/report"}
TRIES, WINDOW_S = 30, 600           # wrong passwords allowed in 10 minutes, for all visitors together
_fails = []
_lock = threading.Lock()


def password():
    p = os.getenv("APP_PASSWORD", "").strip()
    return p if len(p) >= MIN_LEN else None


def _sign(p, until):
    key = hashlib.pbkdf2_hmac("sha256", p.encode(), b"goat-pro-cookie", 100_000)
    return hmac.new(key, str(until).encode(), hashlib.sha256).hexdigest()


_seen = {}                          # cookie -> until, so that the slow hash runs once per login


def valid(cookie, p):
    if not cookie or not p:
        return False
    known = _seen.get((cookie, p))
    if known:
        return known > time.time()
    until, _, sig = cookie.partition(".")
    if not until.isdigit() or int(until) < time.time() or len(sig) != 64:
        return False
    if not hmac.compare_digest(sig, _sign(p, int(until))):
        return False
    if len(_seen) > 50:
        _seen.clear()
    _seen[(cookie, p)] = int(until)
    return True


def status(request):
    p = password()
    return {"locked": bool(p), "logged_in": valid(request.cookies.get(COOKIE), p)}


def _page(msg="", code=200):
    return HTMLResponse(f"""<!DOCTYPE html><html lang="hi"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex"><title>GOAT PRO</title><style>
body{{background:#0a0e1a;color:#e5e7eb;font-family:system-ui,sans-serif;display:grid;place-items:center;min-height:100vh;margin:0}}
form{{background:#111827;border:1px solid #1f2937;border-radius:16px;padding:1.6rem;width:min(92vw,360px);display:grid;gap:.9rem}}
h1{{margin:0;font-size:1.5rem}}input,button{{font-size:1.1rem;padding:.8rem;border-radius:10px;border:1px solid #374151}}
input{{background:#0a0e1a;color:#fff}}button{{background:#10b981;color:#04120c;font-weight:800;border:0}}p{{margin:0;color:#f59e0b}}</style></head>
<body><form method="post" action="/login"><h1>🔒 GOAT PRO</h1><label for="p">पासवर्ड · Password</label>
<input id="p" name="password" type="password" autocomplete="current-password" required autofocus>
<button>खोलें · Open</button><p>{html.escape(msg)}</p></form></body></html>""", status_code=code)


async def login(request: Request):
    p = password()
    if not p:
        return RedirectResponse("/", status_code=303)
    if request.method == "GET":
        return _page()
    body = await request.body()
    given = (parse_qs(body[:2000].decode("utf-8", "ignore")).get("password") or [""])[0].strip()
    now = time.time()
    with _lock:
        _fails[:] = [t for t in _fails if now - t < WINDOW_S]
        if len(_fails) >= TRIES:
            return _page("बहुत बार ग़लत पासवर्ड। 10 मिनट बाद कोशिश करें।", 429)
        if not hmac.compare_digest(given.encode(), p.encode()):
            _fails.append(now)
            return _page("पासवर्ड ग़लत है।", 401)
    until = int(now) + DAYS * 86400
    r = RedirectResponse("/", status_code=303)
    r.set_cookie(COOKIE, f"{until}.{_sign(p, until)}", max_age=DAYS * 86400, httponly=True, samesite="lax",
                 secure=request.headers.get("x-forwarded-proto", request.url.scheme) == "https")
    return r


async def logout(request: Request):
    r = RedirectResponse("/login", status_code=303)
    r.delete_cookie(COOKIE)
    return r


async def guard(request: Request, call_next):
    path, p = request.url.path, password()
    if path not in OPEN:
        if p and not valid(request.cookies.get(COOKIE), p):
            if path.startswith("/api") or request.method not in ("GET", "HEAD"):
                return JSONResponse({"error": "login"}, status_code=401)
            return RedirectResponse("/login", status_code=303)
        if not p and request.method not in ("GET", "HEAD", "OPTIONS"):
            return JSONResponse({"error": "locked", "message": {
                "hi": "🔒 पहले Render में APP_PASSWORD लगाएँ, फिर यह बटन चलेगा।", "en": "🔒 Set APP_PASSWORD in Render first."}}, status_code=403)
    response = await call_next(request)
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Robots-Tag"] = "noindex"
    return response
