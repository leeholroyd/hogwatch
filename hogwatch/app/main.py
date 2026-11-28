import os
import math
import datetime
import ipaddress
import datetime
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, Request, Form, UploadFile, File, HTTPException
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .settings import settings
from . import db, models
from .photos import save_photo
from . import backup
from .backup import start_backup_scheduler

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")
STATIC_DIR = os.path.join(BASE_DIR, "static")


os.makedirs(settings.data_dir, exist_ok=True)
os.makedirs(settings.photos_dir, exist_ok=True)
os.makedirs(settings.backups_dir, exist_ok=True)
os.makedirs(STATIC_DIR, exist_ok=True)

app = FastAPI(title="hogwatch", version="0.1.6")

if os.path.isdir(STATIC_DIR):
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
if os.path.isdir(settings.photos_dir):
    app.mount("/photos", StaticFiles(directory=settings.photos_dir), name="photos")

templates = Jinja2Templates(directory=TEMPLATES_DIR)
templates.env.auto_reload = False


@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError):
    return HTMLResponse(f"<div class='card'><h2>Invalid input</h2><p>{exc}</p><a class='btn' href='{u(request, '/') }'>Home</a></div>", status_code=400)


def _date_ordinal(value):
    try:
        return datetime.date.fromisoformat(str(value)).toordinal()
    except Exception:
        return 0

templates.env.filters["ordinal"] = _date_ordinal


def ingress_path(request: Request) -> str:
    return getattr(request.state, "ingress_path", "") or ""


def u(request: Request, path: str) -> str:
    base = ingress_path(request)
    if not path.startswith("/"):
        path = "/" + path
    return f"{base}{path}"


app.add_middleware(GZipMiddleware, minimum_size=500)

@app.middleware("http")
async def ingress_middleware(request: Request, call_next):
    raw = (request.headers.get("X-Ingress-Path") or "").strip()
    ingress_path = ""
    if raw:
        parts = urlsplit(raw)
        if parts.scheme == "" and parts.netloc == "" and raw.startswith("/") and "\\" not in raw:
            # reject protocol-relative and traversal
            if not raw.startswith("//") and ".." not in raw.split("/"):
                # control chars
                if all(ord(c) >= 32 for c in raw):
                    ingress_path = raw.rstrip("/")
    request.state.ingress_path = ingress_path
    return await call_next(request)


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    client_host = request.client.host if request.client else None
    trusted = True
    if client_host:
        try:
            ip = ipaddress.ip_address(client_host)
            trusted = ip.is_loopback or ip.is_private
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
    if request.url.path.startswith("/photos/") or request.url.path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
    return response


@app.middleware("http")
async def csrf_middleware(request: Request, call_next):
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = request.headers.get("origin")
        if origin:
            host = request.headers.get("host", "")
            allowed = {f"http://{host}", f"https://{host}"}
            # HA ingress requests may carry the HA origin; allow when ingress header present
            if request.headers.get("X-Ingress-Path") and origin not in allowed:
                # be lenient for ingress; HA origin is same site in practice
                pass
            elif origin not in allowed and not request.headers.get("X-Ingress-Path"):
                return HTMLResponse("CSRF check failed", status_code=403)
    return await call_next(request)




@app.on_event("startup")
def startup():
    db.init_db()
    options_path = os.path.join(settings.data_dir, "options.json")
    if os.path.exists(options_path):
        try:
            import json
            opts = json.load(open(options_path))
            # Only apply keys actually present in options; never clobber DB values with env defaults.
            provided = {}
            if "auth_required" in opts:
                settings.auth_required = bool(opts["auth_required"])
            if "auth_user_header" in opts:
                settings.auth_user_header = str(opts["auth_user_header"])
            if "target_release_weight_g" in opts:
                settings.target_release_weight_g = float(opts["target_release_weight_g"])
                provided["target_release_weight_g"] = settings.target_release_weight_g
            if "overwinter_weight_threshold_g" in opts:
                settings.overwinter_weight_threshold_g = float(opts["overwinter_weight_threshold_g"])
                provided["overwinter_weight_threshold_g"] = settings.overwinter_weight_threshold_g
            if "weigh_overdue_days" in opts:
                settings.weigh_overdue_days = int(opts["weigh_overdue_days"])
                provided["weigh_overdue_days"] = settings.weigh_overdue_days
            if "backup_keep" in opts:
                settings.backup_keep = int(opts["backup_keep"])
                provided["backup_keep"] = settings.backup_keep
            if "backup_time" in opts:
                settings.backup_time = str(opts["backup_time"])
            if "seed" in opts:
                settings.seed = bool(opts["seed"])
            if provided:
                # partial update: only provided keys
                db.update_settings_partial(provided)
        except Exception:
            pass
    db.sync_settings_from_db()
    if settings.seed:
        from . import seed
        seed.run()
    start_backup_scheduler()



@app.on_event("shutdown")
def shutdown_event():
    try:
        from .backup import _scheduler as _sched
        if _sched is not None:
            _sched.shutdown(wait=False)
    except Exception:
        pass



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
    return {"ok": ok, "backup": backup.last_backup_status()}


# ---------- home ----------
@app.get("/", response_class=HTMLResponse)
def home(request: Request, q: str = ""):
    hogs = models.list_hedgehogs(status="in_care", search=q or None)
    released = models.list_hedgehogs(status="released", search=q or None)
    overdue = [h for h in hogs if h.get("weigh_overdue")]
    return templates.TemplateResponse(request, "home.html", ctx(request, hogs=hogs, released=released, q=q, overdue_count=len(overdue), weigh_overdue_days=models.settings_weigh_overdue()))


# ---------- intake ----------
@app.get("/hogs/new", response_class=HTMLResponse)
def new_hog_form(request: Request):
    hutches = models.list_hutches()
    return templates.TemplateResponse(request, "hog_form.html", ctx(request, hog=None, hutches=hutches, action="/hogs"))


@app.post("/hogs")
async def create_hog(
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
    if not intake_date:
        intake_date = db.today()
    try:
        datetime.date.fromisoformat(intake_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid intake date")
    if intake_date > db.today():
        raise HTTPException(status_code=400, detail="Intake date cannot be in the future")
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
    # generate tag first so photo filename is unique and validated before insert
    with db.db() as conn:
        tag = models.next_tag(conn)
    data["tag"] = tag
    if photo is not None and photo.filename:
        try:
            photo_path = save_photo(photo.file, f"{tag}-{db.today()}-{__import__('uuid').uuid4().hex[:6]}")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    hog_id = models.create_hedgehog(data, photo_path=photo_path, by_user=getattr(request.state, "user", None))
    if photo_path:
        models.add_photo(hog_id, photo_path, taken_at=data["intake_date"], note="Intake photo", by_user=getattr(request.state, "user", None))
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
    hutches = models.list_hutches()
    # timeline of major events
    events = []
    events.append({"date": hog["intake_date"], "type": "intake", "text": f"Intake ({hog['intake_weight_g']}g)"})
    for ph in photos:
        events.append({"date": ph["taken_at"], "type": "photo", "text": "Photo added", "path": ph["path"]})
    if hog["status"] in ("released", "archived", "transferred", "died") and hog.get("outcome_date"):
        events.append({"date": hog["outcome_date"], "type": hog["status"], "text": hog["status"].replace("_", " ").title()})
    events.sort(key=lambda e: e["date"], reverse=True)
    return templates.TemplateResponse(request,
        "hog_detail.html",
        ctx(request, hog=hog, weights=weights, notes=notes, photos=photos, events=events, target=target, overwinter=overwinter, hutches=hutches),
    )


@app.get("/hogs/{hog_id}/edit", response_class=HTMLResponse)
def edit_hog_form(request: Request, hog_id: int):
    hog = models.get_hedgehog(hog_id)
    if not hog:
        raise HTTPException(404)
    hutches = models.list_hutches()
    return templates.TemplateResponse(request, "hog_form.html", ctx(request, hog=hog, hutches=hutches, action=f"/hogs/{hog_id}"))


@app.post("/hogs/{hog_id}")
async def update_hog(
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
    hog = models.get_hedgehog(hog_id)
    if not hog:
        raise HTTPException(404)
    hutch_id = int(hutch_id) if hutch_id else None
    if intake_date:
        try:
            datetime.date.fromisoformat(intake_date)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid intake date")
        if intake_date > db.today():
            raise HTTPException(status_code=400, detail="Intake date cannot be in the future")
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
    photo_path = None
    if photo is not None and photo.filename:
        try:
            photo_path = save_photo(photo.file, f"{hog['tag']}-{db.today()}-{__import__('uuid').uuid4().hex[:6]}")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        models.add_photo(hog_id, photo_path, taken_at=db.today(), note="Updated photo", by_user=getattr(request.state, "user", None))
    models.update_hedgehog(hog_id, data, photo_path=photo_path)
    return RedirectResponse(url=u(request, f"/hogs/{hog_id}"), status_code=303)


@app.post("/hogs/{hog_id}/photos")
async def add_photo(request: Request, hog_id: int, photo: UploadFile = File(...), taken_at: str = Form(""), note: str = Form("")):
    hog = models.get_hedgehog(hog_id)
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
    # find hog via photo
    # models has no get_photo; query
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
    models.change_status(hog_id, status, outcome_date or None, release_site or None)
    return RedirectResponse(url=u(request, f"/hogs/{hog_id}"), status_code=303)

@app.post("/hogs/{hog_id}/archive")
def archive_hog(request: Request, hog_id: int):
    hog = models.get_hedgehog(hog_id)
    if not hog or hog.get("status") != "released":
        raise HTTPException(status_code=400, detail="Only released hogs can be archived")
    outcome = hog.get("outcome_date")
    models.change_status(hog_id, "archived", outcome_date=outcome or db.today())
    return RedirectResponse(url=u(request, "/"), status_code=303)


# ---------- weigh-in ----------
@app.get("/weigh", response_class=HTMLResponse)
@app.get("/weight", response_class=HTMLResponse)
def weigh_form(request: Request, hog_id: Optional[int] = None):
    hogs = models.list_hedgehogs(status="in_care")
    selected = None
    if hog_id:
        cand = models.get_hedgehog(hog_id)
        if cand and cand.get("status") == "in_care":
            selected = cand
    return templates.TemplateResponse(request, "weigh.html", ctx(request, hogs=hogs, selected=selected))


@app.post("/weigh")
@app.post("/weight")
def weigh_submit(request: Request, hog_id: int = Form(...), grams: float = Form(...), weighed_at: str = Form(""), note: str = Form("")):
    hog = models.get_hedgehog(hog_id)
    if not hog or hog.get("status") != "in_care":
        raise HTTPException(status_code=400, detail="Hog is not in care")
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
    hog = models.get_hedgehog(w["hedgehog_id"])
    return templates.TemplateResponse(request, "weight_edit.html", ctx(request, weight=w, hog=hog))


@app.post("/weights/{weight_id}/edit")
def edit_weight_submit(request: Request, weight_id: int, grams: float = Form(...), weighed_at: str = Form(""), note: str = Form("")):
    w = models.get_weight(weight_id)
    if not w:
        raise HTTPException(404)
    models.update_weight(weight_id, grams, weighed_at or None, note or None)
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
    hog = models.get_hedgehog(hog_id)
    if not hog or hog.get("status") != "in_care":
        raise HTTPException(status_code=400, detail="Hog is not in care")
    if not weighed_at:
        weighed_at = db.today()
    models.add_weight(hog_id, grams, weighed_at, note or None, by_user=getattr(request.state, "user", None))
    hog = models.get_hedgehog(hog_id)
    weights = models.list_weights(hog_id)
    target = models.get_target_weight()
    overwinter = models.get_overwinter_threshold()
    return templates.TemplateResponse(request, "partials/weight_section.html", ctx(request, hog=hog, weights=weights, target=target, overwinter=overwinter))


@app.post("/partials/weights/{weight_id}/delete", response_class=HTMLResponse)
def partial_delete_weight(request: Request, weight_id: int):
    w = models.get_weight(weight_id)
    if not w:
        raise HTTPException(404)
    hog_id = w["hedgehog_id"]
    models.delete_weight(weight_id)
    hog = models.get_hedgehog(hog_id)
    weights = models.list_weights(hog_id)
    target = models.get_target_weight()
    overwinter = models.get_overwinter_threshold()
    return templates.TemplateResponse(request, "partials/weight_section.html", ctx(request, hog=hog, weights=weights, target=target, overwinter=overwinter))


@app.post("/partials/note", response_class=HTMLResponse)
def partial_note(request: Request, hog_id: int = Form(...), type: str = Form(...), text: str = Form(...), noted_at: str = Form("")):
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
    for h in hutches:
        h["occupants"] = models.hutch_occupants(h["id"])
    unhoused = [hog for hog in models.list_hedgehogs(status="in_care") if not hog.get("hutch_id")]
    return templates.TemplateResponse(request, "hutches.html", ctx(request, hutches=hutches, unhoused=unhoused))


@app.get("/hutches/manage", response_class=HTMLResponse)
def hutches_manage(request: Request):
    hutches = models.list_hutches()
    return templates.TemplateResponse(request, "hutches_manage.html", ctx(request, hutches=hutches))


@app.post("/hutches")
def create_hutch(request: Request, label: str = Form(...), notes: str = Form("")):
    try:
        models.create_hutch(label, notes or None)
    except Exception:
        raise HTTPException(status_code=400, detail="Hutch label already exists or invalid")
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
    models.move_hog(hog_id, hutch_id)
    return RedirectResponse(url=u(request, "/hutches"), status_code=303)


# ---------- archive ----------
@app.get("/archive", response_class=HTMLResponse)
def archive(request: Request, q: str = "", year: Optional[str] = None):
    current_year = datetime.date.today().year
    if year is None:
        year_int = current_year
        show_all = False
    elif year == "":
        year_int = None
        show_all = True
    else:
        try:
            year_int = int(year)
            show_all = False
        except ValueError:
            year_int = current_year
            show_all = False
    hogs = models.archive_hogs(search=q or None, year=year_int)
    stats = models.season_stats(year_int if year_int else current_year)
    with db.db() as conn:
        row = conn.execute("SELECT MIN(intake_date) AS d FROM hedgehogs").fetchone()
    min_year = current_year
    if row and row["d"]:
        try:
            min_year = int(str(row["d"])[:4])
        except Exception:
            min_year = current_year
    years = list(range(min_year, current_year + 2))
    return templates.TemplateResponse(request, "archive.html", ctx(request, hogs=hogs, q=q, year=year_int, show_all=show_all, stats=stats, years=years, current_year=current_year))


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
