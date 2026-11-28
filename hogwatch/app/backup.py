import os
import shutil
import datetime
import glob

from apscheduler.schedulers.background import BackgroundScheduler

from .settings import settings

_scheduler = None


def _backup_once():
    try:
        os.makedirs(settings.backups_dir, exist_ok=True)
        src = settings.db_path
        if not os.path.exists(src):
            return
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        dst = os.path.join(settings.backups_dir, f"hogwatch-{stamp}.db")
        shutil.copy2(src, dst)
        # prune
        files = sorted(glob.glob(os.path.join(settings.backups_dir, "hogwatch-*.db")))
        keep = settings.backup_keep
        while len(files) > keep:
            os.remove(files.pop(0))
    except Exception:
        pass


def start_backup_scheduler():
    global _scheduler
    if os.getenv("BACKUP_ENABLED", "true").lower() in ("0", "false", "no"):
        return
    if _scheduler is not None:
        return
    try:
        scheduler = BackgroundScheduler()
        hour, minute = settings.backup_time.split(":")
        scheduler.add_job(_backup_once, "cron", hour=int(hour), minute=int(minute))
        scheduler.start()
        _scheduler = scheduler
    except Exception:
        pass


def run_backup_now():
    _backup_once()
