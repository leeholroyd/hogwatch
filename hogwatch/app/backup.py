import os
import sqlite3
import datetime
import glob
import logging

from apscheduler.schedulers.background import BackgroundScheduler

from .settings import settings

logger = logging.getLogger("hogwatch.backup")
_scheduler = None
_last_backup = {"status": "never", "path": None, "error": None, "at": None}


def _validate_time(value: str):
    hour, minute = value.split(":")
    h, m = int(hour), int(minute)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError("invalid backup time")
    return h, m


def _backup_once():
    global _last_backup
    try:
        os.makedirs(settings.backups_dir, exist_ok=True)
        if not os.path.exists(settings.db_path):
            raise FileNotFoundError("database not found")
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        dst = os.path.join(settings.backups_dir, f"hogwatch-{stamp}.db")
        src_conn = sqlite3.connect(settings.db_path, timeout=30)
        dst_conn = sqlite3.connect(dst)
        try:
            with dst_conn:
                src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()
        # verify
        vconn = sqlite3.connect(dst)
        check = vconn.execute("PRAGMA integrity_check").fetchone()
        vconn.close()
        if not check or check[0] != "ok":
            raise RuntimeError("backup integrity check failed")
        # prune
        files = sorted(glob.glob(os.path.join(settings.backups_dir, "hogwatch-*.db")))
        keep = max(1, settings.backup_keep)
        while len(files) > keep:
            os.remove(files.pop(0))
        _last_backup = {"status": "ok", "path": dst, "error": None, "at": datetime.datetime.now().isoformat()}
        logger.info("backup created: %s", dst)
    except Exception as exc:
        _last_backup = {"status": "error", "path": None, "error": str(exc), "at": datetime.datetime.now().isoformat()}
        logger.error("backup failed: %s", exc)


def start_backup_scheduler():
    global _scheduler
    if os.getenv("BACKUP_ENABLED", "true").lower() in ("0", "false", "no"):
        return
    if _scheduler is not None:
        return
    try:
        h, m = _validate_time(settings.backup_time)
    except Exception as exc:
        logger.error("invalid BACKUP_TIME %r: %s", settings.backup_time, exc)
        return
    try:
        scheduler = BackgroundScheduler()
        scheduler.add_job(_backup_once, "cron", hour=h, minute=m)
        scheduler.start()
        _scheduler = scheduler
    except Exception as exc:
        logger.error("scheduler start failed: %s", exc)


def run_backup_now():
    _backup_once()


def last_backup_status():
    if _last_backup.get("status") == "never":
        files = sorted(glob.glob(os.path.join(settings.backups_dir, "hogwatch-*.db")))
        if files:
            return {"status": "ok", "path": files[-1], "error": None, "at": None}
    return dict(_last_backup)
