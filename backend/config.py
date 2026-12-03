"""Application settings, database URL normalization, and Vietnam (UTC+7) time helpers."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
STATIC_DIR = FRONTEND_DIR / "static"

load_dotenv(BASE_DIR / ".env")


def normalize_database_url(raw_url: str | None) -> str:
    """Normalize PostgreSQL scheme to psycopg2 for SQLAlchemy 2.x and fallback to SQLite."""
    cleaned = (raw_url or "").strip()
    if not cleaned:
        return "sqlite:///./lora_tracker.db"
    if cleaned.startswith("postgres://"):
        return "postgresql+psycopg2://" + cleaned[len("postgres://") :]
    if cleaned.startswith("postgresql://"):
        return "postgresql+psycopg2://" + cleaned[len("postgresql://") :]
    return cleaned


def _parse_cors_origins(raw: str | None) -> list[str]:
    if not raw or not raw.strip():
        return ["*"]
    origins = [item.strip() for item in raw.split(",") if item.strip()]
    return origins or ["*"]


DATABASE_URL: str = normalize_database_url(os.getenv("DATABASE_URL"))
IS_SQLITE: bool = DATABASE_URL.startswith("sqlite")

API_KEY: str = os.getenv("API_KEY") or "lora-secret-key-2026"
ADMIN_PASSWORD: str = os.getenv("ADMIN_PASSWORD") or "admin123"
CORS_ORIGINS: list[str] = _parse_cors_origins(os.getenv("CORS_ORIGINS"))

# Fixed UTC+7 offset avoids external tzdata dependency on minimal containers/Windows.
VN_TZ = timezone(timedelta(hours=7))


def utc_now() -> datetime:
    """Return current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def ensure_utc(dt: datetime | None) -> datetime | None:
    """Ensure a datetime object is timezone-aware in UTC."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_iso_utc(dt: datetime | None) -> str | None:
    """Format a datetime as an ISO-8601 UTC string."""
    aware = ensure_utc(dt)
    return aware.isoformat() if aware is not None else None


def to_vn_str(dt: datetime | None) -> str | None:
    """Format a datetime in Vietnam local time (UTC+7)."""
    aware = ensure_utc(dt)
    if aware is None:
        return None
    return aware.astimezone(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")


def vn_day_utc_bounds(date_str: str | None = None) -> tuple[datetime, datetime, str]:
    """Return (start_utc, end_utc, resolved_yyyy_mm_dd) for a Vietnam (UTC+7) calendar day."""
    if date_str and date_str.strip():
        parsed = datetime.strptime(date_str.strip(), "%Y-%m-%d").date()
    else:
        parsed = utc_now().astimezone(VN_TZ).date()

    start_vn = datetime(parsed.year, parsed.month, parsed.day, 0, 0, 0, tzinfo=VN_TZ)
    end_vn = start_vn + timedelta(days=1)
    return start_vn.astimezone(timezone.utc), end_vn.astimezone(timezone.utc), parsed.isoformat()
