import os
from dataclasses import dataclass


@dataclass
class Settings:
    data_dir: str = os.getenv("DATA_DIR", "/data")
    port: int = int(os.getenv("PORT", "8000"))
    auth_user_header: str = os.getenv("AUTH_USER_HEADER", "X-Forwarded-User")
    auth_required: bool = os.getenv("AUTH_REQUIRED", "false").lower() in ("1", "true", "yes")
    target_release_weight_g: float = float(os.getenv("TARGET_RELEASE_WEIGHT_G", "1000"))
    overwinter_weight_threshold_g: float = float(os.getenv("OVERWINTER_WEIGHT_THRESHOLD_G", "1200"))
    weigh_overdue_days: int = int(os.getenv("WEIGH_OVERDUE_DAYS", "2"))
    photo_max_px: int = int(os.getenv("PHOTO_MAX_PX", "1200"))
    backup_keep: int = int(os.getenv("BACKUP_KEEP", "14"))
    backup_time: str = os.getenv("BACKUP_TIME", "02:00")
    seed: bool = os.getenv("SEED", "false").lower() in ("1", "true", "yes")

    @property
    def db_path(self) -> str:
        return os.path.join(self.data_dir, "hogwatch.db")

    @property
    def photos_dir(self) -> str:
        return os.path.join(self.data_dir, "photos")

    @property
    def backups_dir(self) -> str:
        return os.path.join(self.data_dir, "backups")


settings = Settings()
