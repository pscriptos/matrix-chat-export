"""Settings from environment variables."""

import logging
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)


@dataclass
class Settings:
    data: Path
    app_password: str
    public_url: str = ""
    tz: ZoneInfo = field(default_factory=lambda: ZoneInfo("Europe/Berlin"))

    @classmethod
    def from_env(cls) -> "Settings":
        password = os.environ.get("APP_PASSWORD", "")
        if not password:
            password = secrets.token_urlsafe(12)
            logger.warning("APP_PASSWORD ist nicht gesetzt. Passwort bis zum nächsten Neustart: %s", password)
        return cls(
            data=Path(os.environ.get("DATA_DIR", "/app")),
            app_password=password,
            public_url=os.environ.get("PUBLIC_URL", "").rstrip("/"),
            tz=ZoneInfo(os.environ.get("TZ") or "Europe/Berlin"),
        )
