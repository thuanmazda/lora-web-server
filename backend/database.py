"""SQLAlchemy engine, cross-DB UTC datetime type, models, and initialization."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Generator

from sqlalchemy import (
    Column,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    create_engine,
    inspect,
    select,
    text,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, declarative_base, sessionmaker
from sqlalchemy.types import TypeDecorator

from backend.config import DATABASE_URL, IS_SQLITE, utc_now


class UTCDateTime(TypeDecorator):
    """Store UTC timestamps compatibly across PostgreSQL (TIMESTAMPTZ) and SQLite."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        aware_utc = (
            value.replace(tzinfo=timezone.utc)
            if value.tzinfo is None
            else value.astimezone(timezone.utc)
        )
        if dialect.name == "sqlite":
            # SQLite stores datetimes as text; stripping tzinfo keeps lexicographic ordering consistent.
            return aware_utc.replace(tzinfo=None)
        return aware_utc

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


if IS_SQLITE:
    engine = create_engine(
        DATABASE_URL,
        connect_args={"check_same_thread": False},
        future=True,
    )
else:
    engine = create_engine(
        DATABASE_URL,
        pool_pre_ping=True,
        pool_recycle=300,
        future=True,
    )

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
)

Base = declarative_base()


class Vehicle(Base):
    """Latest snapshot and status of each tracked LoRa vehicle."""

    __tablename__ = "vehicles"

    vehicle_id = Column(Integer, primary_key=True, autoincrement=False)
    name = Column(String(120), nullable=False)
    status = Column(String(20), nullable=False, default="STOPPED")
    last_seq = Column(Integer, nullable=True)
    last_gps_fix = Column(Integer, nullable=False, default=0)
    last_lat = Column(Float, nullable=True)
    last_lng = Column(Float, nullable=True)
    last_speed_kmh = Column(Float, nullable=False, default=0.0)
    last_rssi = Column(Integer, nullable=True)
    last_snr = Column(Float, nullable=True)
    last_seen_at = Column(UTCDateTime, nullable=False, default=utc_now)


class TelemetryLog(Base):
    """Historical telemetry packets and computed RF/kinematic metrics."""

    __tablename__ = "telemetry_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    vehicle_id = Column(Integer, index=True, nullable=False)
    session_tag = Column(String(64), index=True, nullable=False)
    seq = Column(Integer, nullable=False)
    received_at = Column(UTCDateTime, index=True, nullable=False, default=utc_now)
    gps_fix = Column(Integer, nullable=False)
    lat = Column(Float, nullable=False)
    lng = Column(Float, nullable=False)
    raw_speed_kmh = Column(Float, nullable=False, default=0.0)
    filtered_speed_kmh = Column(Float, nullable=False, default=0.0)
    step_distance_m = Column(Float, nullable=False, default=0.0)
    rssi = Column(Integer, nullable=False)
    snr = Column(Float, nullable=False)
    freq_err = Column(Float, nullable=True, default=0.0)
    distance_to_gw_m = Column(Float, nullable=True)
    lost_packets_before = Column(Integer, nullable=False, default=0)

    __table_args__ = (
        Index("ix_telemetry_vehicle_time", "vehicle_id", "received_at"),
        Index("ix_telemetry_session_time", "session_tag", "received_at"),
    )


class GatewayConfig(Base):
    """Singleton gateway location and active LoRa experiment configuration."""

    __tablename__ = "gateway_config"

    id = Column(Integer, primary_key=True, autoincrement=False, default=1)
    gw_lat = Column(Float, nullable=False, default=10.803750)
    gw_lng = Column(Float, nullable=False, default=106.703550)
    session_tag = Column(String(64), nullable=False, default="SF7_Test1")
    sf = Column(Integer, nullable=False, default=7)
    bw_khz = Column(Integer, nullable=False, default=125)
    offline_timeout_s = Column(Integer, nullable=False, default=45)


class MeasurementSession(Base):
    """Registered measurement sessions (session_tag) and their spreading factor."""

    __tablename__ = "measurement_sessions"

    session_tag = Column(String(64), primary_key=True)
    sf = Column(Integer, nullable=False, default=7)
    created_at = Column(UTCDateTime, nullable=False, default=utc_now)


def ensure_session_exists(
    db: Session, session_tag: str, sf: int = 7
) -> MeasurementSession:
    """Return MeasurementSession for session_tag, creating it if missing."""
    tag = session_tag.strip()
    existing = db.get(MeasurementSession, tag)
    if existing is not None:
        return existing

    created = MeasurementSession(session_tag=tag, sf=sf, created_at=utc_now())
    db.add(created)
    try:
        db.commit()
        db.refresh(created)
    except IntegrityError:
        db.rollback()
        created = db.get(MeasurementSession, tag)
        if created is None:
            raise
    return created


def get_or_create_gateway_config(db: Session) -> GatewayConfig:
    """Return singleton GatewayConfig (id=1), creating defaults if missing."""
    cfg = db.get(GatewayConfig, 1)
    if cfg is not None:
        return cfg

    cfg = GatewayConfig(
        id=1,
        gw_lat=10.803750,
        gw_lng=106.703550,
        session_tag="SF7_Test1",
        sf=7,
        bw_khz=125,
        offline_timeout_s=45,
    )
    db.add(cfg)
    try:
        db.commit()
        db.refresh(cfg)
    except IntegrityError:
        db.rollback()
        cfg = db.get(GatewayConfig, 1)
        if cfg is None:
            raise
    return cfg


def init_db() -> None:
    """Create database tables if absent, migrate missing columns, and seed gateway config."""
    Base.metadata.create_all(bind=engine)
    inspector = inspect(engine)
    if inspector.has_table("telemetry_logs"):
        existing_cols = {
            col["name"] for col in inspector.get_columns("telemetry_logs")
        }
        if "freq_err" not in existing_cols:
            with engine.begin() as conn:
                conn.execute(
                    text("ALTER TABLE telemetry_logs ADD COLUMN freq_err FLOAT DEFAULT 0")
                )
    with SessionLocal() as db:
        cfg = get_or_create_gateway_config(db)
        ensure_session_exists(db, cfg.session_tag, cfg.sf)
        existing_tags = list(
            db.scalars(select(TelemetryLog.session_tag).distinct()).all()
        )
        for tag in existing_tags:
            if tag and tag.strip():
                ensure_session_exists(db, tag.strip(), cfg.sf)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped SQLAlchemy session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
