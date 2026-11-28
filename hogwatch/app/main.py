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


app = FastAPI(title="hogwatch", version="0.1.17", lifespan=lifespan)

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


def ctx(request: Request, **kwargs):
    return {"request": request, "user": getattr(request.state, "user", None), "root_path": ingress_path(request), "today": db.today(), **kwargs}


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
def home(request: Request, q: str = "", all_released: int = 0):
    hogs = models.list_hedgehogs(status="in_care", search=q or None)
    limit = None if all_released else RELEASED_PAGE
    released = models.list_hedgehogs(status="released", search=q or None, limit=limit)
    released_total = models.count_hedgehogs(status="released", search=q or None) if limit else len(released)
    overdue = [h for h in hogs if h.get("weigh_overdue")]
    return templates.TemplateResponse(request, "home.html", ctx(
        request, hogs=hogs, released=released, released_total=released_total, q=q,
        overdue_count=len(overdue), weigh_overdue_days=models.settings_weigh_overdue()))


# ---------- intake ----------
@app.get("/hogs/new", response_class=HTMLResponse)
def new_hog_form(request: Request):
    hutches = models.list_hutches()
    return templates.TemplateResponse(request, "hog_form.html", ctx(request, hog=None, hutches=hutches, action=u(request, "/hogs")))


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
    if hutch_id is not None and models.get_hutch(hutch_id) is None:
        raise HTTPException(status_code=400, detail="Hutch does not exist")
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
    target = models.get_target_weight()
    overwinter = models.get_overwinter_threshold()
    events = []
    events.append({"date": hog["intake_date"], "type": "intake", "text": f"Intake ({hog['intake_weight_g']}g)"})
    for ph in photos:
        events.append({"date": ph["taken_at"], "type": "photo", "text": "Photo added", "path": ph["path"]})
    if hog["status"] in ("released", "archived", "transferred", "died") and hog.get("outcome_date"):
        events.append({"date": hog["outcome_date"], "type": hog["status"], "text": hog["status"].replace("_", " ").title()})
    events.sort(key=lambda e: e["date"], reverse=True)
    return templates.TemplateResponse(request,
        "hog_detail.html",
        ctx(request, hog=hog, weights=weights, notes=notes, photos=photos, events=events, target=target, overwinter=overwinter),
    )


@app.get("/hogs/{hog_id}/edit", response_class=HTMLResponse)
def edit_hog_form(request: Request, hog_id: int):
    hog = models.get_hedgehog_row(hog_id)
    if not hog:
        raise HTTPException(404)
    hutches = models.list_hutches()
    return templates.TemplateResponse(request, "hog_form.html", ctx(request, hog=hog, hutches=hutches, action=u(request, f"/hogs/{hog_id}")))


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
    hog = models.get_hedgehog_row(hog_id)
    if not hog:
        raise HTTPException(404)
    hutch_id = int(hutch_id) if hutch_id else None
    if hutch_id is not None and models.get_hutch(hutch_id) is None:
        raise HTTPException(status_code=400, detail="Hutch does not exist")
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
    hog = models.get_hedgehog_row(hog_id)
    if not hog:
        raise HTTPException(404)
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
    models.update_hedgehog(hog_id, {}, photo_path=path)
    return RedirectResponse(url=u(request, f"/hogs/{hog_id}"), status_code=303)


@app.post("/hogs/{hog_id}/status")
def update_status(request: Request, hog_id: int, status: str = Form(...), outcome_date: str = Form(""), release_site: str = Form("")):
    if outcome_date:
        try:
            datetime.date.fromisoformat(outcome_date)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid outcome date")
    models.change_status(hog_id, status, outcome_date or None, release_site or None)
    return RedirectResponse(url=u(request, f"/hogs/{hog_id}"), status_code=303)

@app.post("/hogs/{hog_id}/archive")
def archive_hog(request: Request, hog_id: int):
    hog = models.get_hedgehog_row(hog_id)
    if not hog or hog.get("status") != "released":
        raise HTTPException(status_code=400, detail="Only released hogs can be archived")
    outcome = hog.get("outcome_date")
    models.change_status(hog_id, "archived", outcome_date=outcome or db.today())
    return RedirectResponse(url=u(request, "/"), status_code=303)


# ---------- weigh-in ----------
def _require_weighable(hog):
    """Weights can be recorded for any hog (including released ones, e.g. post-release or after a
    return to care) except one that has died."""
    if not hog:
        raise HTTPException(status_code=404, detail="Hog not found")
    if hog.get("status") == "died":
        raise HTTPException(status_code=400, detail="Can't add a weight to a hog that has died")
    return hog


@app.get("/weigh", response_class=HTMLResponse)
@app.get("/weight", response_class=HTMLResponse)
def weigh_form(request: Request, hog_id: Optional[int] = None):
    hogs = models.list_in_care_brief()
    selected = None
    if hog_id:
        cand = models.get_hedgehog_row(hog_id)
        if cand and cand.get("status") != "died":
            selected = cand
            if not any(h["id"] == cand["id"] for h in hogs):
                hogs = [{"id": cand["id"], "tag": cand["tag"], "name": cand["name"], "status": cand["status"]}] + hogs
    return templates.TemplateResponse(request, "weigh.html", ctx(request, hogs=hogs, selected=selected))


@app.post("/weigh")
@app.post("/weight")
def weigh_submit(request: Request, hog_id: int = Form(...), grams: float = Form(...), weighed_at: str = Form(""), note: str = Form("")):
    _require_weighable(models.get_hedgehog_row(hog_id))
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
    hog = models.get_hedgehog_row(w["hedgehog_id"])
    return templates.TemplateResponse(request, "weight_edit.html", ctx(request, weight=w, hog=hog))


@app.post("/weights/{weight_id}/edit")
def edit_weight_submit(request: Request, weight_id: int, grams: float = Form(...), weighed_at: str = Form(""), note: str = Form("")):
    w = models.get_weight(weight_id)
    if not w:
        raise HTTPException(404)
    models.update_weight(weight_id, grams, weighed_at or None, note)
    return RedirectResponse(url=u(request, f"/hogs/{w['hedgehog_id']}"), status_code=303)


@app.post("/weights/{weight_id}/delete")
def delete_weight_submit(request: Request, weight_id: int):
    w = models.get_weight(weight_id)
    if not w:
        raise HTTPException(404)
    hog_id = w["hedgehog_id"]
    models.delete_weight(weight_id)
    return RedirectResponse(url=u(request, f"/hogs/{hog_id}"), status_code=303)


@app.post("/partials/weight", response_class=HTMLResponse)
def partial_weight(request: Request, hog_id: int = Form(...), grams: float = Form(...), weighed_at: str = Form(""), note: str = Form("")):
    _require_weighable(models.get_hedgehog_row(hog_id))
    if not weighed_at:
        weighed_at = db.today()
    models.add_weight(hog_id, grams, weighed_at, note or None, by_user=getattr(request.state, "user", None))
    weights = models.list_weights(hog_id)
    target = models.get_target_weight()
    overwinter = models.get_overwinter_threshold()
    return templates.TemplateResponse(request, "partials/weight_section.html", ctx(request, weights=weights, target=target, overwinter=overwinter))


@app.post("/partials/weights/{weight_id}/delete", response_class=HTMLResponse)
def partial_delete_weight(request: Request, weight_id: int):
    w = models.get_weight(weight_id)
    if not w:
        raise HTTPException(404)
    hog_id = w["hedgehog_id"]
    models.delete_weight(weight_id)
    weights = models.list_weights(hog_id)
    target = models.get_target_weight()
    overwinter = models.get_overwinter_threshold()
    return templates.TemplateResponse(request, "partials/weight_section.html", ctx(request, weights=weights, target=target, overwinter=overwinter))


@app.post("/partials/note", response_class=HTMLResponse)
def partial_note(request: Request, hog_id: int = Form(...), type: str = Form(...), text: str = Form(...), noted_at: str = Form("")):
    if noted_at:
        try:
            datetime.datetime.fromisoformat(noted_at)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid note timestamp")
    if "HX-Request" not in request.headers:
        models.add_note(hog_id, type, text, noted_at or None, by_user=getattr(request.state, "user", None))
        return RedirectResponse(url=u(request, f"/hogs/{hog_id}"), status_code=303)
    models.add_note(hog_id, type, text, noted_at or None, by_user=getattr(request.state, "user", None))
    notes = models.list_notes(hog_id)
    return templates.TemplateResponse(request, "partials/notes_list.html", ctx(request, notes=notes))


# ---------- hutches ----------
@app.get("/hutches", response_class=HTMLResponse)
def hutches_view(request: Request):
    hutches = models.list_hutches()
    in_care = models.list_hedgehogs(status="in_care")  # one query for every hutch
    by_hutch = {h["id"]: [] for h in hutches}
    unhoused = []
    for hog in sorted(in_care, key=lambda x: x["tag"]):
        by_hutch.get(hog["hutch_id"], unhoused).append(hog)
    for h in hutches:
        h["occupants"] = by_hutch[h["id"]]
    return templates.TemplateResponse(request, "hutches.html", ctx(request, hutches=hutches, unhoused=unhoused))


@app.get("/hutches/manage", response_class=HTMLResponse)
def hutches_manage(request: Request):
    hutches = models.list_hutches()
    return templates.TemplateResponse(request, "hutches_manage.html", ctx(request, hutches=hutches))


@app.post("/hutches")
def create_hutch(request: Request, label: str = Form(...), notes: str = Form("")):
    try:
        models.create_hutch(label, notes or None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(url=u(request, "/hutches/manage"), status_code=303)


@app.post("/hutches/{hutch_id}/delete")
def delete_hutch(request: Request, hutch_id: int):
    models.delete_hutch(hutch_id)
    return RedirectResponse(url=u(request, "/hutches/manage"), status_code=303)


@app.post("/hutches/move")
def move_hog(request: Request, hog_id: int = Form(...), hutch_id: Optional[str] = Form(None)):
    try:
        hutch_id = int(hutch_id) if hutch_id else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid hutch")
    if hutch_id is not None and models.get_hutch(hutch_id) is None:
        raise HTTPException(status_code=400, detail="Hutch does not exist")
    models.move_hog(hog_id, hutch_id)
    return RedirectResponse(url=u(request, "/hutches"), status_code=303)


# ---------- archive ----------
@app.get("/archive", response_class=HTMLResponse)
def archive(request: Request, q: str = "", year: Optional[str] = None, page: int = 1):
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
    total = models.count_archive(search=q or None, year=year_int)
    pages = max(1, math.ceil(total / ARCHIVE_PAGE))
    page = min(page, pages)
    hogs = models.archive_hogs(search=q or None, year=year_int, limit=ARCHIVE_PAGE, offset=(page - 1) * ARCHIVE_PAGE)
    stats = models.season_stats(year_int) if year_int else None
    years = models.archive_years()
    return templates.TemplateResponse(request, "archive.html", ctx(
        request, hogs=hogs, q=q, year=year_int, show_all=show_all, stats=stats, years=years,
        current_year=current_year, page=page, pages=pages, total=total))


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


# ---------- api ----------
@app.get("/api/hogs/{hog_id}/weights")
def api_weights(hog_id: int):
    return JSONResponse(models.list_weights(hog_id))


@app.get("/hogs/{hog_id}/weights")
def hog_weights_alias(hog_id: int):
    return JSONResponse(models.list_weights(hog_id))
