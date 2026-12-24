"""Settings, read from environment variables. Secrets never live in the repo."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

EAT = timezone(timedelta(hours=3))  # Kenya, no daylight saving


def now_eat() -> datetime:
    """Current time as naive EAT, the convention for every Kipimo timestamp."""
    return datetime.now(EAT).replace(tzinfo=None)


def from_epoch(ts: str | int | float) -> datetime:
    return datetime.fromtimestamp(int(ts), EAT).replace(tzinfo=None)


def _int_list(v: str) -> list[int]:
    return [int(x) for x in v.split(",") if x.strip()]


@dataclass
class WAConfig:
    token: str = ""                # system-user access token for the Cloud API
    phone_number_id: str = ""      # the sending number's id (not the number itself)
    waba_id: str = ""              # WhatsApp Business Account id, for template submission
    app_secret: str = ""           # verifies webhook signatures
    verify_token: str = ""         # webhook subscription handshake
    graph_version: str = "v23.0"   # check Meta's changelog; versions expire
    dry_run: bool = True           # record payloads instead of calling Meta
    reminder_minutes: list[int] = field(default_factory=lambda: [60, 240])
    retry_minutes: int = 120       # "No answer" tap: remind again after this long
    quiet_start: int = 21          # no non-urgent messages from 21:00 ...
    quiet_end: int = 7             # ... until 07:00 EAT
    fresh_minutes: int = 30        # a lead this new is in a live conversation: skip quiet hours
    max_attempts: int = 3
    brand: str = "Kipimo"          # name used in opt-out confirmations; match the display name

    @classmethod
    def from_env(cls) -> "WAConfig":
        e = os.environ.get
        return cls(
            token=e("KIPIMO_WA_TOKEN", ""),
            phone_number_id=e("KIPIMO_WA_PHONE_NUMBER_ID", ""),
            waba_id=e("KIPIMO_WA_WABA_ID", ""),
            app_secret=e("KIPIMO_WA_APP_SECRET", ""),
            verify_token=e("KIPIMO_WA_VERIFY_TOKEN", ""),
            graph_version=e("KIPIMO_GRAPH_VERSION", "v23.0"),
            dry_run=e("KIPIMO_WA_DRY_RUN", "1") != "0",
            reminder_minutes=_int_list(e("KIPIMO_WA_REMINDER_MINUTES", "60,240")),
            retry_minutes=int(e("KIPIMO_WA_RETRY_MINUTES", "120")),
            quiet_start=int(e("KIPIMO_WA_QUIET_START", "21")),
            quiet_end=int(e("KIPIMO_WA_QUIET_END", "7")),
            brand=e("KIPIMO_WA_BRAND", "Kipimo"),
        )

    def in_quiet_hours(self, t: datetime) -> bool:
        h = t.hour
        if self.quiet_start > self.quiet_end:
            return h >= self.quiet_start or h < self.quiet_end
        return self.quiet_start <= h < self.quiet_end

    def quiet_ends_at(self, t: datetime) -> datetime:
        end = t.replace(hour=self.quiet_end, minute=0, second=0, microsecond=0)
        return end if end > t else end + timedelta(days=1)
