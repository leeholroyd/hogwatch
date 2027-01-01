import os
import math
import logging
import datetime
import ipaddress
import sqlite3
from contextlib import asynccontextmanager, closing
from urllib.parse import urlsplit
from typing import Optional

from fastapi import FastAPI, Request, Form, UploadFile, File, HTTPException
from starlette.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .settings import settings
from . import db, models
from .photos import save_photo, delete_photo_file, ensure_thumbnails
from . import backup
from .backup import start_backup_scheduler

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")
STATIC_DIR = os.path.join(BASE_DIR, "static")
RELEASED_PAGE = 30
ARCHIVE_PAGE = 50
LOCATION_COOKIE = "hogwatch_location"

logger = logging.getLogger("hogwatch")

HA_INGRESS_GATEWAY = "172.30.32.2/32"


def _load_ha_options() -> bool:
    """Apply Home Assistant add-on options to runtime settings (before the DB is created).

    Options only seed a fresh database; afterwards the in-app Settings page owns the values.
    Returns True when running as an HA add-on.
    """
    options_path = os.path.join(settings.data_dir, "options.json")
    if not os.path.exists(options_path):
        return False
    import json
    try:
        with open(options_path) as fh:
            opts = json.load(fh)
    except Exception as exc:
        logger.error("could not read %s: %s", options_path, exc)
        return True

    def _num(key, lo, hi, cast):
        if key not in opts:
            return None
        try:
            v = cast(opts[key])
            if not math.isfinite(v) or v < lo or v > hi:
                raise ValueError("out of range")
            return v
        except (TypeError, ValueError) as exc:
            logger.error("ignoring invalid add-on option %s=%r: %s", key, opts[key], exc)
            return None

    v = _num("target_release_weight_g", 1, 10000, float)
    if v is not None:
        settings.target_release_weight_g = v
    v = _num("overwinter_weight_threshold_g", 1, 10000, float)
    if v is not None:
        settings.overwinter_weight_threshold_g = v
    v = _num("weigh_overdue_days", 0, 365, int)
    if v is not None:
        settings.weigh_overdue_days = v
    v = _num("backup_keep", 1, 365, int)
    if v is not None:
        settings.backup_keep = v
    v = _num("photo_max_px", 64, 4096, int)
    if v is not None:
        settings.photo_max_px = v
    if "auth_required" in opts:
        settings.auth_required = bool(opts["auth_required"])
    if isinstance(opts.get("auth_user_header"), str) and opts["auth_user_header"].strip():
        settings.auth_user_header = opts["auth_user_header"].strip()
    if isinstance(opts.get("backup_time"), str):
        try:
            backup._validate_time(opts["backup_time"])
            settings.backup_time = opts["backup_time"]
        except Exception:
            logger.error("ignoring invalid add-on option backup_time=%r", opts["backup_time"])
    if "seed" in opts:
        settings.seed = bool(opts["seed"])
    extra = opts.get("csrf_trusted_origins")
    if isinstance(extra, str) and extra.strip() and not os.getenv("CSRF_TRUSTED_ORIGINS"):
        os.environ["CSRF_TRUSTED_ORIGINS"] = extra.strip()
    return True


@asynccontextmanager
async def lifespan(app):
    is_ha = _load_ha_options()
    if is_ha and not os.getenv("TRUSTED_PROXIES"):
        # The Supervisor ingress gateway is the only client that can reach us in HA mode.
        os.environ["TRUSTED_PROXIES"] = HA_INGRESS_GATEWAY
    db.init_db()           # fresh DB is seeded from the (option/env) values above
    db.sync_settings_from_db()  # existing DB wins over options/env afterwards
    made = ensure_thumbnails()  # photos from before thumbnails existed
    if made:
        logger.info("created %d missing photo thumbnails", made)
    if settings.seed:
        from . import seed
        seed.run()
    start_backup_scheduler()
    yield
    try:
        from .backup import _scheduler as _sched
        if _sched is not None:
            _sched.shutdown(wait=False)
    except Exception:
        pass
    try:
        with closing(sqlite3.connect(settings.db_path)) as c:
            c.execute("PRAGMA optimize")
    except Exception:
        pass


app = FastAPI(title="hogwatch", version="0.2.2", lifespan=lifespan)

if os.path.isdir(STATIC_DIR):
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
if os.path.isdir(settings.photos_dir):
    app.mount("/photos", StaticFiles(directory=settings.photos_dir), name="photos")

templates = Jinja2Templates(directory=TEMPLATES_DIR)
templates.env.auto_reload = False


def _date_ordinal(value):
    try:
        return datetime.date.fromisoformat(str(value)).toordinal()
    except Exception:
        return 0

templates.env.filters["ordinal"] = _date_ordinal


def _grams(value):
    """431.0 -> '431g', 431.5 -> '431.5g', None -> '—'."""
    if value is None:
        return "—"
    try:
        v = round(float(value), 1)
    except (TypeError, ValueError):
        return str(value)
    return f"{v:.0f}g" if v == int(v) else f"{v:.1f}g"

templates.env.filters["grams"] = _grams


def _parse_day(value):
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _day(value):
    """'2026-10-18' -> '18 Oct' this year, '18 Oct 2025' otherwise. Unparseable values pass through."""
    d = _parse_day(value)
    if d is None:
        return value or "—"
    fmt = f"{d.day} {d:%b}"
    return fmt if d.year == datetime.date.today().year else f"{fmt} {d.year}"


def _when(value):
    """Timestamp -> '18 Oct 09:00'. Stored UTC ('...Z') values are shown in the server's local time;
    times typed into the form (no zone) are shown as entered. A bare date shows as a day."""
    if not value:
        return "—"
    text = str(value)
    if len(text) <= 10:
        return _day(text)
    try:
        dt = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if dt.tzinfo is not None:
        dt = dt.astimezone()
    return f"{_day(dt.date().isoformat())} {dt:%H:%M}"


def _ago(value):
    """Days since a date: 'today', 'yesterday', '3 days ago'."""
    d = _parse_day(value)
    if d is None:
        return "never"
    n = (datetime.date.today() - d).days
    if n <= 0:
        return "today"
    if n == 1:
        return "yesterday"
    return f"{n} days ago"


templates.env.filters["day"] = _day
templates.env.filters["when"] = _when
templates.env.filters["ago"] = _ago


@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError):
    import html as _html
    msg = _html.escape(str(exc))
    return HTMLResponse(f"<div class='card'><h2>Invalid input</h2><p>{msg}</p><a class='btn' href='{u(request, '/') }'>Home</a></div>", status_code=400)


class TextGZip:
    """GZip for HTML/CSS/JS/CSV only. Photos are already compressed, so they bypass it."""

    # Level 6: best ratio in measurements. Starlette's default (9) was ~6x slower on a 3 MB CSV
    # export and produced a larger file.
    def __init__(self, app, minimum_size: int = 500, compresslevel: int = 6):
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size, compresslevel=compresslevel)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not scope["path"].startswith("/photos/"):
            await self.gzip(scope, receive, send)
        else:
            await self.app(scope, receive, send)


app.add_middleware(TextGZip)


@app.middleware("http")
async def ingress_middleware(request: Request, call_next):
    raw = (request.headers.get("X-Ingress-Path") or "").strip()
    ingress_path = ""
    if raw:
        parts = urlsplit(raw)
        if parts.scheme == "" and parts.netloc == "" and raw.startswith("/") and not raw.startswith("//"):
            if ".." not in raw.split("/") and "\\" not in raw and all(ord(c) >= 32 for c in raw):
                ingress_path = raw.rstrip("/")
    request.state.ingress_path = ingress_path
    return await call_next(request)


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    client_host = request.client.host if request.client else None
    trusted = False
    if client_host is None:
        trusted = True
    else:
        try:
            ip = ipaddress.ip_address(client_host)
            if ip.is_loopback:
                trusted = True
            else:
                for cidr in [x.strip() for x in os.getenv("TRUSTED_PROXIES", "").split(",") if x.strip()]:
                    try:
                        if ip in ipaddress.ip_network(cidr, strict=False):
                            trusted = True
                            break
                    except ValueError:
                        pass
        except ValueError:
            trusted = False
    user = None
    if trusted:
        user = request.headers.get(settings.auth_user_header)
        if not user:
            for h in ("X-Remote-User-Name", "X-Remote-User-ID", "X-Forwarded-User"):
                v = request.headers.get(h)
                if v:
                    user = v
                    break
    request.state.user = user
    if settings.auth_required and not user and not request.url.path.startswith("/healthz"):
        return HTMLResponse("Unauthorized", status_code=401)
    return await call_next(request)


@app.middleware("http")
async def cache_photos_middleware(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/photos/"):
        response.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
    elif request.url.path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "public, max-age=300")
    return response


def _csrf_allowed(request: Request) -> bool:
    """Same-origin check for state-changing requests.

    1. Sec-Fetch-Site (sent by every current browser, set by the browser itself, not forgeable by a web
       page, and forwarded unchanged by the Home Assistant ingress proxy). This does not depend on the
       Host header, which proxies in front of Home Assistant often rewrite.
    2. Fallback for browsers without it: compare Origin with Host (plus CSRF_TRUSTED_ORIGINS).
       htmx requests carry a custom header that a cross-site page cannot send without CORS approval.
    """
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        return site in ("same-origin", "none")
    origin = request.headers.get("origin")
    if not origin:
        return True  # not a cross-site browser form post (older browsers, curl, health probes)
    if request.headers.get("hx-request"):
        return True
    host = request.headers.get("host", "")
    allowed = {f"http://{host}", f"https://{host}"}
    allowed |= {o.strip().rstrip("/") for o in os.getenv("CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()}
    return origin.rstrip("/") in allowed


@app.middleware("http")
async def csrf_middleware(request: Request, call_next):
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and not _csrf_allowed(request):
        h = request.headers
        logger.warning(
            "CSRF rejected: %s %s origin=%.200r host=%.200r sec-fetch-site=%.50r "
            "(if this is a legitimate user, set CSRF_TRUSTED_ORIGINS to their browser-facing origin)",
            request.method, request.url.path, h.get("origin"), h.get("host"), h.get("sec-fetch-site"))
        return HTMLResponse("CSRF check failed", status_code=403)
    return await call_next(request)



def ingress_path(request: Request) -> str:
    return getattr(request.state, "ingress_path", "") or ""


def u(request: Request, path: str) -> str:
    base = ingress_path(request)
    if not path.startswith("/"):
        path = "/" + path
    return f"{base}{path}"


def _user(request: Request):
    return getattr(request.state, "user", None)


# ---------- current location ----------
# Each browser picks the location it is working at (cookie). It is a convenience for scoping lists and
# preventing accidental edits of another location's hogs - not access control: anyone can switch.
def all_locations(request: Request) -> list:
    locs = getattr(request.state, "locations", None)
    if locs is None:
        locs = models.list_locations()
        request.state.locations = locs
    return locs


def current_location(request: Request) -> dict:
    locs = all_locations(request)
    raw = request.cookies.get(LOCATION_COOKIE, "")
    if raw.isdigit():
        for loc in locs:
            if loc["id"] == int(raw):
                return loc
    return locs[0]


def current_location_id(request: Request) -> int:
    return current_location(request)["id"]


def _location_name(request: Request, location_id) -> str:
    for loc in all_locations(request):
        if loc["id"] == location_id:
            return loc["name"]
    return "another location"


def require_here(request: Request, hog):
    """A hog's record can only be changed from the location that currently holds it."""
    if not hog:
        raise HTTPException(status_code=404, detail="Hog not found")
    if hog.get("location_id") != current_location_id(request):
        where = _location_name(request, hog.get("location_id"))
        raise HTTPException(status_code=403, detail=f"{hog.get('tag')} is at {where}. Switch to {where} to change it.")
    return hog


def _require_hutch_here(request: Request, hutch_id):
    if hutch_id is None:
        return
    hutch = models.get_hutch(hutch_id)
    if hutch is None:
        raise HTTPException(status_code=400, detail="Hutch does not exist")
    if hutch.get("location_id") != current_location_id(request):
        raise HTTPException(status_code=400, detail="That hutch belongs to another location")


def _block_outcome_while_in_transit(hog_id: int, new_status: str):
    if new_status != "in_care" and models.has_pending_transfer(hog_id):
        raise HTTPException(status_code=400, detail="This hog has a transfer pending - cancel it before recording an outcome")


def _safe_next(path: str) -> str:
    """An in-app path to return to after switching location; anything odd falls back to home."""
    if not path or not path.startswith("/") or path.startswith("//") or "\\" in path or any(ord(c) < 32 for c in path):
        return "/"
    if urlsplit(path).scheme or urlsplit(path).netloc or ".." in path.split("/"):
        return "/"
    return path


def ctx(request: Request, **kwargs):
    return {"request": request, "user": _user(request), "root_path": ingress_path(request), "today": db.today(),
            "locations": all_locations(request), "current_location": current_location(request), **kwargs}


# ---------- health ----------
@app.get("/healthz")
def healthz():
    ok = True
    try:
        with db.db() as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception:
        ok = False
    status = 200 if ok else 503
    return JSONResponse({"ok": ok, "backup": backup.last_backup_status()}, status_code=status)


# ---------- home ----------
@app.get("/", response_class=HTMLResponse)
def home(request: Request, q: str = "", all_released: int = 0, overdue: int = 0, show_hidden: int = 0):
    limit = None if all_released else RELEASED_PAGE
    data = models.home_lists(current_location_id(request), search=q or None, released_limit=limit,
                             show_hidden=bool(show_hidden))
    # overdue first, otherwise newest intake first (sort is stable)
    data["hogs"].sort(key=lambda h: not h.get("weigh_overdue"))
    overdue_count = sum(1 for h in data["hogs"] if h.get("weigh_overdue"))
    in_care_total = len(data["hogs"])
    if overdue:
        data["hogs"] = [h for h in data["hogs"] if h.get("weigh_overdue")]
    return templates.TemplateResponse(request, "home.html", ctx(
        request, q=q, overdue_count=overdue_count, overdue_only=bool(overdue), in_care_total=in_care_total,
        show_hidden=bool(show_hidden),
        weigh_overdue_days=models.settings_weigh_overdue(), **data))


# ---------- intake ----------
@app.get("/hogs/new", response_class=HTMLResponse)
def new_hog_form(request: Request):
    hutches = models.list_hutches(current_location_id(request))
    return templates.TemplateResponse(request, "hog_form.html", ctx(request, hog=None, hutches=hutches, action="/hogs"))


@app.post("/hogs")
def create_hog(
    request: Request,
    name: str = Form(""),
    intake_date: str = Form(""),
    found_location: str = Form(""),
    finder_name: str = Form(""),
    finder_contact: str = Form(""),
    reason: str = Form(""),
    sex: str = Form("unknown"),
    age_class: str = Form("adult"),
    intake_weight_g: float = Form(...),
    hutch_id: Optional[str] = Form(None),
    photo: Optional[UploadFile] = File(None),
):
    hutch_id = int(hutch_id) if hutch_id else None
    _require_hutch_here(request, hutch_id)
    if not intake_date:
        intake_date = db.today()
    try:
        datetime.date.fromisoformat(intake_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid intake date")
    if intake_date > db.today():
        raise HTTPException(status_code=400, detail="Intake date cannot be in the future")
    if not math.isfinite(intake_weight_g) or intake_weight_g <= 0:
        raise HTTPException(status_code=400, detail="Intake weight must be positive")
    data = {
        "name": name or None,
        "intake_date": intake_date,
        "found_location": found_location or None,
        "finder_name": finder_name or None,
        "finder_contact": finder_contact or None,
        "reason": reason or None,
        "sex": sex,
        "age_class": age_class,
        "intake_weight_g": intake_weight_g,
        "hutch_id": hutch_id,
        "status": "in_care",
        "location_id": current_location_id(request),
    }
    photo_path = None
    if photo is not None and photo.filename:
        try:
            photo_path = save_photo(photo.file, f"{'placeholder'}-{db.today()}-{__import__('uuid').uuid4().hex[:6]}")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    try:
        hog_id = models.create_hedgehog(data, photo_path=None, by_user=getattr(request.state, "user", None))
    except ValueError as exc:
        if photo_path:
            delete_photo_file(photo_path)
        raise HTTPException(status_code=400, detail=str(exc))
    hog = models.get_hedgehog(hog_id)
    tag = hog["tag"]
    # rename saved photo to real tag if it used a placeholder
    if photo_path and photo_path.startswith("placeholder-"):
        new_path = f"{tag}-{intake_date}-{__import__('uuid').uuid4().hex[:6]}.jpg"
        import os as _os
        old_full = _os.path.join(settings.photos_dir, photo_path)
        new_full = _os.path.join(settings.photos_dir, new_path)
        try:
            _os.rename(old_full, new_full)
            thumb_old = _os.path.join(settings.photos_dir, "thumb_" + photo_path)
            thumb_new = _os.path.join(settings.photos_dir, "thumb_" + new_path)
            if _os.path.exists(thumb_old):
                _os.rename(thumb_old, thumb_new)
        except OSError:
            pass
        photo_path = new_path
        models.add_photo(hog_id, photo_path, taken_at=intake_date, note="Intake photo", by_user=getattr(request.state, "user", None))
        models.update_hedgehog(hog_id, {}, photo_path=photo_path)
    return RedirectResponse(url=u(request, f"/hogs/{hog_id}"), status_code=303)


# ---------- hog detail ----------
@app.get("/hogs/{hog_id}", response_class=HTMLResponse)
def hog_detail(request: Request, hog_id: int):
    hog = models.get_hedgehog(hog_id)
    if not hog:
        raise HTTPException(404)
    weights = models.list_weights(hog_id)
    notes = models.list_notes(hog_id)
    photos = models.list_photos(hog_id)
    transfers, sightings = models.hog_history(hog_id)
    target = models.get_target_weight()
    overwinter = models.get_overwinter_threshold()
    here = current_location_id(request)
    editable = hog["location_id"] == here
    pending = next((t for t in transfers if t["status"] == "pending"), None)
    events = []
    events.append({"date": hog["intake_date"], "type": "intake", "text": f"Intake ({_grams(hog['intake_weight_g'])})"})
    for ph in photos:
        events.append({"date": ph["taken_at"], "type": "photo", "text": "Photo added", "path": ph["path"]})
    for s in sightings:
        events.append({"date": s["seen_at"], "type": "sighting",
                       "text": "Seen" + (f" at {s['place']}" if s.get("place") else "")})
    for t in transfers:
        if t["status"] == "accepted":
            events.append({"date": t["resolved_at"][:10], "type": "transferred",
                           "text": f"Moved from {t['from_name']} to {t['to_name']}"})
        elif t["status"] == "cancelled":
            events.append({"date": t["resolved_at"][:10], "type": "transfer",
                           "text": f"Transfer from {t['from_name']} to {t['to_name']} cancelled"})
        else:
            events.append({"date": t["requested_at"][:10], "type": "transfer",
                           "text": f"Transfer to {t['to_name']} requested"})
    if hog["status"] in ("released", "archived", "transferred", "died") and hog.get("outcome_date"):
        events.append({"date": hog["outcome_date"], "type": hog["status"], "text": hog["status"].replace("_", " ").title()})
    events.sort(key=lambda e: e["date"], reverse=True)
    return templates.TemplateResponse(request,
        "hog_detail.html",
        ctx(request, hog=hog, weights=weights, notes=notes, photos=photos, events=events, target=target,
            overwinter=overwinter, editable=editable, pending=pending, transfers=transfers, sightings=sightings,
            can_sight=hog["status"] in models.SIGHTABLE_STATUS,
            can_receive=bool(pending and pending["to_location_id"] == here)),
    )


@app.get("/hogs/{hog_id}/edit", response_class=HTMLResponse)
def edit_hog_form(request: Request, hog_id: int):
    hog = require_here(request, models.get_hedgehog_row(hog_id))
    hutches = models.list_hutches(hog["location_id"])
    return templates.TemplateResponse(request, "hog_form.html", ctx(request, hog=hog, hutches=hutches, action=f"/hogs/{hog_id}"))


@app.post("/hogs/{hog_id}")
def update_hog(
    request: Request,
    hog_id: int,
    name: str = Form(""),
    intake_date: str = Form(""),
    found_location: str = Form(""),
    finder_name: str = Form(""),
    finder_contact: str = Form(""),
    reason: str = Form(""),
    sex: str = Form("unknown"),
    age_class: str = Form("adult"),
    intake_weight_g: float = Form(...),
    hutch_id: Optional[str] = Form(None),
    status: str = Form("in_care"),
    outcome_date: str = Form(""),
    release_site: str = Form(""),
    photo: Optional[UploadFile] = File(None),
):
    hog = require_here(request, models.get_hedgehog_row(hog_id))
    hutch_id = int(hutch_id) if hutch_id else None
    _require_hutch_here(request, hutch_id)
    _block_outcome_while_in_transit(hog_id, status)
    if intake_date:
        try:
            datetime.date.fromisoformat(intake_date)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid intake date")
        if intake_date > db.today():
            raise HTTPException(status_code=400, detail="Intake date cannot be in the future")
    if outcome_date:
        try:
            datetime.date.fromisoformat(outcome_date)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid outcome date")
    if not math.isfinite(intake_weight_g) or intake_weight_g <= 0:
        raise HTTPException(status_code=400, detail="Intake weight must be positive")
    data = {
        "name": name or None,
        "intake_date": intake_date or hog["intake_date"],
        "found_location": found_location or None,
        "finder_name": finder_name or None,
        "finder_contact": finder_contact or None,
        "reason": reason or None,
        "sex": sex,
        "age_class": age_class,
        "intake_weight_g": intake_weight_g,
        "hutch_id": hutch_id,
        "status": status,
        "outcome_date": outcome_date or None,
        "release_site": release_site or None,
    }
    try:
        models.update_hedgehog(hog_id, data, photo_path=None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if photo is not None and photo.filename:
        try:
            photo_path = save_photo(photo.file, f"{hog['tag']}-{db.today()}-{__import__('uuid').uuid4().hex[:6]}")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        models.add_photo(hog_id, photo_path, taken_at=db.today(), note="Updated photo", by_user=getattr(request.state, "user", None))
        models.update_hedgehog(hog_id, {}, photo_path=photo_path)
    return RedirectResponse(url=u(request, f"/hogs/{hog_id}"), status_code=303)


@app.post("/hogs/{hog_id}/photos")
def add_photo(request: Request, hog_id: int, photo: UploadFile = File(...), taken_at: str = Form(""), note: str = Form("")):
    hog = require_here(request, models.get_hedgehog_row(hog_id))
    if not taken_at:
        taken_at = db.today()
    try:
        datetime.date.fromisoformat(taken_at)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid photo date")
    if taken_at > db.today():
        raise HTTPException(status_code=400, detail="Photo date cannot be in the future")
    try:
        path = save_photo(photo.file, f"{hog['tag']}-{taken_at}-{__import__('uuid').uuid4().hex[:6]}")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    models.add_photo(hog_id, path, taken_at, note or None, by_user=getattr(request.state, "user", None))
    return RedirectResponse(url=u(request, f"/hogs/{hog_id}"), status_code=303)


@app.post("/photo/{photo_id}/delete")
def delete_photo_submit(request: Request, photo_id: int):
    from app import db as _db
    with _db.db() as conn:
        row = conn.execute("SELECT hedgehog_id FROM photos WHERE id=?", (photo_id,)).fetchone()
    if not row:
        raise HTTPException(404)
    hog_id = row["hedgehog_id"]
    require_here(request, models.get_hedgehog_row(hog_id))
    models.delete_photo(photo_id)
    return RedirectResponse(url=u(request, f"/hogs/{hog_id}"), status_code=303)


@app.post("/photo/{photo_id}/profile")
def set_profile_photo(request: Request, photo_id: int):
    from app import db as _db
    with _db.db() as conn:
        row = conn.execute("SELECT hedgehog_id, path FROM photos WHERE id=?", (photo_id,)).fetchone()
    if not row:
        raise HTTPException(404)
    hog_id = row["hedgehog_id"]
    path = row["path"]
    require_here(request, models.get_hedgehog_row(hog_id))
    models.update_hedgehog(hog_id, {}, photo_path=path)
    return RedirectResponse(url=u(request, f"/hogs/{hog_id}"), status_code=303)


@app.post("/hogs/{hog_id}/status")
def update_status(request: Request, hog_id: int, status: str = Form(...), outcome_date: str = Form(""), release_site: str = Form("")):
    if outcome_date:
        try:
            datetime.date.fromisoformat(outcome_date)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid outcome date")
    hog = require_here(request, models.get_hedgehog_row(hog_id))
    _block_outcome_while_in_transit(hog_id, status)
    models.change_status(hog_id, status, outcome_date or None, release_site or None)
    return RedirectResponse(url=u(request, f"/hogs/{hog_id}"), status_code=303)

@app.post("/hogs/{hog_id}/archive")
def archive_hog(request: Request, hog_id: int):
    hog = require_here(request, models.get_hedgehog_row(hog_id))
    if hog.get("status") != "released":
        raise HTTPException(status_code=400, detail="Only released hogs can be archived")
    outcome = hog.get("outcome_date")
    models.change_status(hog_id, "archived", outcome_date=outcome or db.today())
    return RedirectResponse(url=u(request, "/"), status_code=303)


# ---------- weigh-in ----------
def _require_weighable(request: Request, hog):
    """Weights can be recorded for any hog (including released ones, e.g. post-release or after a
    return to care) except one that has died."""
    require_here(request, hog)
    if hog.get("status") == "died":
        raise HTTPException(status_code=400, detail="Can't add a weight to a hog that has died")
    return hog


@app.get("/weigh", response_class=HTMLResponse)
@app.get("/weight", response_class=HTMLResponse)
def weigh_form(request: Request, hog_id: Optional[int] = None):
    here = current_location_id(request)
    hogs = models.list_in_care_brief(here)
    selected = None
    if hog_id:
        cand = models.get_hedgehog_row(hog_id)
        if cand and cand.get("status") != "died" and cand.get("location_id") == here:
            selected = cand
            if not any(h["id"] == cand["id"] for h in hogs):
                hogs = [{"id": cand["id"], "tag": cand["tag"], "name": cand["name"], "status": cand["status"]}] + hogs
    return templates.TemplateResponse(request, "weigh.html", ctx(request, hogs=hogs, selected=selected))


@app.post("/weigh")
@app.post("/weight")
def weigh_submit(request: Request, hog_id: int = Form(...), grams: float = Form(...), weighed_at: str = Form(""), note: str = Form("")):
    _require_weighable(request, models.get_hedgehog_row(hog_id))
    if not weighed_at:
        weighed_at = db.today()
    models.add_weight(hog_id, grams, weighed_at, note or None, by_user=getattr(request.state, "user", None))
    return RedirectResponse(url=u(request, f"/hogs/{hog_id}"), status_code=303)


# ---------- partials for htmx ----------
@app.get("/weights/{weight_id}/edit", response_class=HTMLResponse)
def edit_weight_form(request: Request, weight_id: int):
    w = models.get_weight(weight_id)
    if not w:
        raise HTTPException(404)
    hog = require_here(request, models.get_hedgehog_row(w["hedgehog_id"]))
    return templates.TemplateResponse(request, "weight_edit.html", ctx(request, weight=w, hog=hog))


@app.post("/weights/{weight_id}/edit")
def edit_weight_submit(request: Request, weight_id: int, grams: float = Form(...), weighed_at: str = Form(""), note: str = Form("")):
    w = models.get_weight(weight_id)
    if not w:
        raise HTTPException(404)
    require_here(request, models.get_hedgehog_row(w["hedgehog_id"]))
    models.update_weight(weight_id, grams, weighed_at or None, note)
    return RedirectResponse(url=u(request, f"/hogs/{w['hedgehog_id']}"), status_code=303)


@app.post("/weights/{weight_id}/delete")
def delete_weight_submit(request: Request, weight_id: int):
    w = models.get_weight(weight_id)
    if not w:
        raise HTTPException(404)
    hog_id = w["hedgehog_id"]
    require_here(request, models.get_hedgehog_row(hog_id))
    models.delete_weight(weight_id)
    return RedirectResponse(url=u(request, f"/hogs/{hog_id}"), status_code=303)


@app.post("/partials/weight", response_class=HTMLResponse)
def partial_weight(request: Request, hog_id: int = Form(...), grams: float = Form(...), weighed_at: str = Form(""), note: str = Form("")):
    _require_weighable(request, models.get_hedgehog_row(hog_id))
    if not weighed_at:
        weighed_at = db.today()
    models.add_weight(hog_id, grams, weighed_at, note or None, by_user=getattr(request.state, "user", None))
    weights = models.list_weights(hog_id)
    target = models.get_target_weight()
    overwinter = models.get_overwinter_threshold()
    return templates.TemplateResponse(request, "partials/weight_section.html", ctx(request, weights=weights, target=target, overwinter=overwinter, editable=True))


@app.post("/partials/weights/{weight_id}/delete", response_class=HTMLResponse)
def partial_delete_weight(request: Request, weight_id: int):
    w = models.get_weight(weight_id)
    if not w:
        raise HTTPException(404)
    hog_id = w["hedgehog_id"]
    require_here(request, models.get_hedgehog_row(hog_id))
    models.delete_weight(weight_id)
    weights = models.list_weights(hog_id)
    target = models.get_target_weight()
    overwinter = models.get_overwinter_threshold()
    return templates.TemplateResponse(request, "partials/weight_section.html", ctx(request, weights=weights, target=target, overwinter=overwinter, editable=True))


@app.post("/partials/note", response_class=HTMLResponse)
def partial_note(request: Request, hog_id: int = Form(...), type: str = Form(...), text: str = Form(...), noted_at: str = Form("")):
    if noted_at:
        try:
            datetime.datetime.fromisoformat(noted_at)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid note timestamp")
    require_here(request, models.get_hedgehog_row(hog_id))
    if "HX-Request" not in request.headers:
        models.add_note(hog_id, type, text, noted_at or None, by_user=getattr(request.state, "user", None))
        return RedirectResponse(url=u(request, f"/hogs/{hog_id}"), status_code=303)
    models.add_note(hog_id, type, text, noted_at or None, by_user=getattr(request.state, "user", None))
    notes = models.list_notes(hog_id)
    return templates.TemplateResponse(request, "partials/notes_list.html", ctx(request, notes=notes))


# ---------- hutches ----------
@app.get("/hutches", response_class=HTMLResponse)
def hutches_view(request: Request):
    here = current_location_id(request)
    hutches = models.list_hutches(here)
    in_care = models.list_hedgehogs(status="in_care", location_id=here)  # one query for every hutch
    by_hutch = {h["id"]: [] for h in hutches}
    unhoused = []
    for hog in sorted(in_care, key=lambda x: x["tag"]):
        by_hutch.get(hog["hutch_id"], unhoused).append(hog)
    for h in hutches:
        h["occupants"] = by_hutch[h["id"]]
    return templates.TemplateResponse(request, "hutches.html", ctx(request, hutches=hutches, unhoused=unhoused))


@app.get("/hutches/manage", response_class=HTMLResponse)
def hutches_manage(request: Request):
    hutches = models.list_hutches(current_location_id(request))
    return templates.TemplateResponse(request, "hutches_manage.html", ctx(request, hutches=hutches))


@app.post("/hutches")
def create_hutch(request: Request, label: str = Form(...), notes: str = Form("")):
    try:
        models.create_hutch(label, notes or None, location_id=current_location_id(request))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(url=u(request, "/hutches/manage"), status_code=303)


@app.post("/hutches/{hutch_id}/delete")
def delete_hutch(request: Request, hutch_id: int):
    _require_hutch_here(request, hutch_id)
    models.delete_hutch(hutch_id)
    return RedirectResponse(url=u(request, "/hutches/manage"), status_code=303)


@app.post("/hutches/move")
def move_hog(request: Request, hog_id: int = Form(...), hutch_id: Optional[str] = Form(None)):
    try:
        hutch_id = int(hutch_id) if hutch_id else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid hutch")
    _require_hutch_here(request, hutch_id)
    require_here(request, models.get_hedgehog_row(hog_id))
    models.move_hog(hog_id, hutch_id)
    return RedirectResponse(url=u(request, "/hutches"), status_code=303)


# Declared after /hutches/move, which this pattern would otherwise swallow.
@app.post("/hutches/{hutch_id}")
def update_hutch(request: Request, hutch_id: int, label: str = Form(...), notes: str = Form("")):
    _require_hutch_here(request, hutch_id)
    try:
        models.update_hutch(hutch_id, label, notes.strip() or None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(url=u(request, "/hutches/manage"), status_code=303)


# ---------- archive ----------
@app.get("/archive", response_class=HTMLResponse)
def archive(request: Request, q: str = "", year: Optional[str] = None, page: int = 1, all_locations: int = 0):
    current_year = datetime.date.today().year
    if year is None:
        year_int, show_all = current_year, False
    elif year == "":
        year_int, show_all = None, True
    else:
        try:
            year_int, show_all = int(year), False
        except ValueError:
            year_int, show_all = current_year, False
    page = max(1, page)
    loc = None if all_locations else current_location_id(request)
    total = models.count_archive(search=q or None, year=year_int, location_id=loc)
    pages = max(1, math.ceil(total / ARCHIVE_PAGE))
    page = min(page, pages)
    hogs = models.archive_hogs(search=q or None, year=year_int, limit=ARCHIVE_PAGE, offset=(page - 1) * ARCHIVE_PAGE, location_id=loc)
    stats = models.season_stats(year_int, location_id=loc) if year_int else None
    years = models.archive_years()
    return templates.TemplateResponse(request, "archive.html", ctx(
        request, hogs=hogs, q=q, year=year_int, show_all=show_all, stats=stats, years=years,
        current_year=current_year, page=page, pages=pages, total=total, all_locations=1 if all_locations else 0))


# ---------- export ----------
@app.get("/export.csv")
def export_csv():
    data = models.export_csv()
    return StreamingResponse(iter([data]), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=hogwatch-export.csv"})


# ---------- settings ----------
@app.get("/settings", response_class=HTMLResponse)
def settings_form(request: Request):
    row = None
    with db.db() as conn:
        row = db.get_settings_row(conn)
    return templates.TemplateResponse(request, "settings.html", ctx(request, settings_row=row))


@app.post("/settings")
def settings_update(request: Request, target_release_weight_g: float = Form(...), overwinter_weight_threshold_g: float = Form(...),
                    weigh_overdue_days: int = Form(...), photo_max_px: int = Form(...), backup_keep: int = Form(...)):
    for v in (target_release_weight_g, overwinter_weight_threshold_g):
        if not math.isfinite(v) or v < 1 or v > 10000:
            raise HTTPException(status_code=400, detail="weight out of range")
    if weigh_overdue_days < 0 or weigh_overdue_days > 365:
        raise HTTPException(status_code=400, detail="overdue days out of range")
    if photo_max_px < 64 or photo_max_px > 4096:
        raise HTTPException(status_code=400, detail="photo max px out of range")
    if backup_keep < 1 or backup_keep > 365:
        raise HTTPException(status_code=400, detail="backup keep out of range")
    db.update_settings_row({
        "target_release_weight_g": target_release_weight_g,
        "overwinter_weight_threshold_g": overwinter_weight_threshold_g,
        "weigh_overdue_days": weigh_overdue_days,
        "photo_max_px": photo_max_px,
        "backup_keep": backup_keep,
    })
    return RedirectResponse(url=u(request, "/settings"), status_code=303)


# ---------- locations ----------
@app.post("/location")
def switch_location(request: Request, location_id: int = Form(...), next: str = Form("/")):
    if not any(loc["id"] == location_id for loc in all_locations(request)):
        raise HTTPException(status_code=400, detail="Unknown location")
    resp = RedirectResponse(url=u(request, _safe_next(next)), status_code=303)
    resp.set_cookie(LOCATION_COOKIE, str(location_id), max_age=400 * 24 * 3600, httponly=True, samesite="lax", path="/")
    return resp


@app.get("/locations", response_class=HTMLResponse)
def locations_page(request: Request):
    return templates.TemplateResponse(request, "locations.html", ctx(request, rows=models.list_locations_with_counts()))


@app.post("/locations")
def create_location(request: Request, name: str = Form(...), notes: str = Form("")):
    try:
        models.create_location(name, notes.strip() or None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(url=u(request, "/locations"), status_code=303)


@app.post("/locations/{location_id}")
def update_location(request: Request, location_id: int, name: str = Form(...), notes: str = Form("")):
    try:
        models.update_location(location_id, name, notes.strip() or None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(url=u(request, "/locations"), status_code=303)


@app.post("/locations/{location_id}/delete")
def delete_location(request: Request, location_id: int):
    try:
        models.delete_location(location_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(url=u(request, "/locations"), status_code=303)


# ---------- transfers ----------
@app.post("/hogs/{hog_id}/transfer")
def request_transfer(request: Request, hog_id: int, to_location_id: int = Form(...), reason: str = Form("")):
    require_here(request, models.get_hedgehog_row(hog_id))
    try:
        models.request_transfer(hog_id, to_location_id, reason.strip() or None, by_user=_user(request))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(url=u(request, f"/hogs/{hog_id}"), status_code=303)


def _pending_transfer(transfer_id: int):
    t = models.get_transfer(transfer_id)
    if not t:
        raise HTTPException(status_code=404, detail="Transfer not found")
    if t["status"] != "pending":
        raise HTTPException(status_code=400, detail=f"This transfer is already {t['status']}")
    return t


@app.post("/transfers/{transfer_id}/accept")
def accept_transfer(request: Request, transfer_id: int):
    t = _pending_transfer(transfer_id)
    if t["to_location_id"] != current_location_id(request):
        raise HTTPException(status_code=403, detail=f"Only {t['to_name']} can accept this transfer. Switch to {t['to_name']} first.")
    try:
        hog_id = models.accept_transfer(transfer_id, by_user=_user(request))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(url=u(request, f"/hogs/{hog_id}"), status_code=303)


@app.post("/transfers/{transfer_id}/cancel")
def cancel_transfer(request: Request, transfer_id: int, next: str = Form("")):
    """Sender withdraws, or receiver declines."""
    t = _pending_transfer(transfer_id)
    if current_location_id(request) not in (t["from_location_id"], t["to_location_id"]):
        raise HTTPException(status_code=403, detail="Only the sending or receiving location can cancel this transfer")
    try:
        hog_id = models.cancel_transfer(transfer_id, by_user=_user(request))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(url=u(request, _safe_next(next) if next else f"/hogs/{hog_id}"), status_code=303)


# ---------- hide transferred-out hogs ----------
@app.post("/hogs/{hog_id}/hide")
def hide_transferred(request: Request, hog_id: int):
    try:
        models.hide_transferred(current_location_id(request), hog_id, by_user=_user(request))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(url=u(request, "/"), status_code=303)


@app.post("/hogs/{hog_id}/unhide")
def unhide_transferred(request: Request, hog_id: int):
    models.unhide_transferred(current_location_id(request), hog_id)
    return RedirectResponse(url=u(request, "/?show_hidden=1"), status_code=303)


# ---------- sightings ----------
def _require_sightable(request: Request, hog_id: int):
    hog = require_here(request, models.get_hedgehog_row(hog_id))
    if hog.get("status") not in models.SIGHTABLE_STATUS:
        raise HTTPException(status_code=400, detail="Sightings can only be added for a released hog")
    return hog


@app.get("/hogs/{hog_id}/sighting", response_class=HTMLResponse)
def sighting_form(request: Request, hog_id: int):
    hog = _require_sightable(request, hog_id)
    return templates.TemplateResponse(request, "sighting.html", ctx(request, hog=hog))


@app.post("/hogs/{hog_id}/sightings")
def add_sighting(request: Request, hog_id: int, seen_at: str = Form(""), place: str = Form(""),
                 note: str = Form(""), next: str = Form("")):
    _require_sightable(request, hog_id)
    try:
        models.add_sighting(hog_id, seen_at or None, place.strip() or None, note.strip() or None, by_user=_user(request))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(url=u(request, _safe_next(next) if next else f"/hogs/{hog_id}"), status_code=303)


@app.post("/sightings/{sighting_id}/delete")
def delete_sighting(request: Request, sighting_id: int):
    s = models.get_sighting(sighting_id)
    if not s:
        raise HTTPException(status_code=404, detail="Sighting not found")
    require_here(request, models.get_hedgehog_row(s["hedgehog_id"]))
    models.delete_sighting(sighting_id)
    return RedirectResponse(url=u(request, f"/hogs/{s['hedgehog_id']}"), status_code=303)


# ---------- api ----------
@app.get("/api/hogs/{hog_id}/weights")
def api_weights(hog_id: int):
    return JSONResponse(models.list_weights(hog_id))


@app.get("/hogs/{hog_id}/weights")
def hog_weights_alias(hog_id: int):
    return JSONResponse(models.list_weights(hog_id))
