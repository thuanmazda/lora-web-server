"""FastAPI application: REST endpoints, WebSocket broadcaster, auth, and offline monitor."""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import re
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any

from fastapi import (
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case, delete, func, select, text, update
from sqlalchemy.orm import Session

from backend.config import (
    ADMIN_PASSWORD,
    API_KEY,
    CORS_ORIGINS,
    FRONTEND_DIR,
    IS_SQLITE,
    STATIC_DIR,
    ensure_utc,
    to_iso_utc,
    to_vn_str,
    utc_now,
    vn_day_utc_bounds,
)
from backend.database import (
    GatewayConfig,
    MeasurementSession,
    SessionLocal,
    TelemetryLog,
    Vehicle,
    ensure_session_exists,
    get_db,
    get_or_create_gateway_config,
    init_db,
)
from backend.processing import compute_lost_packets, process_gps_motion

logger = logging.getLogger("lora_tracker")


class TelemetryIn(BaseModel):
    """Payload accepted by POST /api/telemetry and batch items."""

    model_config = ConfigDict(extra="ignore")

    vehicle_id: int
    seq: int = Field(..., ge=0)
    gps_fix: int = Field(..., ge=0)
    lat: float = Field(..., ge=-90.0, le=90.0)
    lng: float = Field(..., ge=-180.0, le=180.0)
    rssi: int
    snr: float
    freq_err: float | None = 0.0


class TelemetryBatchIn(BaseModel):
    """Payload accepted by POST /api/telemetry/batch."""

    model_config = ConfigDict(extra="ignore")

    packets: list[TelemetryIn] = Field(..., max_length=50)


class GatewayConfigUpdate(BaseModel):
    """Payload accepted by PUT /api/admin/config."""

    gw_lat: float = Field(..., ge=-90.0, le=90.0)
    gw_lng: float = Field(..., ge=-180.0, le=180.0)
    session_tag: str = Field(..., min_length=1, max_length=64)
    sf: int = Field(..., ge=6, le=12)
    bw_khz: int = Field(..., gt=0, le=1000)
    offline_timeout_s: int = Field(..., ge=5, le=3600)


class SessionCreate(BaseModel):
    """Payload accepted by POST /api/admin/sessions."""

    session_tag: str = Field(..., min_length=1, max_length=64)
    sf: int = Field(default=7, ge=6, le=12)
    activate: bool = True


class SessionUpdate(BaseModel):
    """Payload accepted by PUT /api/admin/sessions/{session_tag}."""

    new_session_tag: str = Field(..., min_length=1, max_length=64)
    sf: int = Field(..., ge=6, le=12)


def _validate_session_tag(raw_tag: str) -> str:
    tag = (raw_tag or "").strip()
    if not tag or len(tag) > 64 or any(ch in tag for ch in ("/", "?", "#", "%")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tên phiên đo không hợp lệ (không rỗng, tối đa 64 ký tự và không chứa / ? # %)",
        )
    return tag


def _sync_registered_sessions(db: Session, cfg: GatewayConfig) -> None:
    """Ensure active config tag and any log tags exist in measurement_sessions."""
    ensure_session_exists(db, cfg.session_tag, cfg.sf)
    log_tags = list(db.scalars(select(TelemetryLog.session_tag).distinct()).all())
    for tag in log_tags:
        if tag and tag.strip():
            ensure_session_exists(db, tag.strip(), cfg.sf)


class ConnectionManager:
    """Manage active WebSocket clients for live map and dashboard updates."""

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        async with self._lock:
            self._connections.add(websocket)

    async def disconnect(self, websocket: WebSocket) -> None:
        async with self._lock:
            self._connections.discard(websocket)

    async def broadcast_json(self, payload: dict[str, Any]) -> None:
        async with self._lock:
            targets = list(self._connections)
        if not targets:
            return

        stale: list[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_json(payload)
            except Exception:
                stale.append(ws)

        if stale:
            async with self._lock:
                for ws in stale:
                    self._connections.discard(ws)


ws_manager = ConnectionManager()


def verify_api_key(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> str:
    """Validate X-API-Key header for telemetry ingestion."""
    if not x_api_key or not secrets.compare_digest(x_api_key, API_KEY):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="X-API-Key không hợp lệ hoặc bị thiếu",
        )
    return x_api_key


def verify_admin_password(
    x_admin_password: str | None = Header(default=None, alias="X-Admin-Password"),
) -> str:
    """Validate X-Admin-Password header for admin endpoints."""
    if not x_admin_password or not secrets.compare_digest(x_admin_password, ADMIN_PASSWORD):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Mật khẩu quản trị không đúng",
        )
    return x_admin_password


def _serialize_gateway_config(cfg: GatewayConfig) -> dict[str, Any]:
    return {
        "id": cfg.id,
        "gw_lat": cfg.gw_lat,
        "gw_lng": cfg.gw_lng,
        "session_tag": cfg.session_tag,
        "sf": cfg.sf,
        "bw_khz": cfg.bw_khz,
        "offline_timeout_s": cfg.offline_timeout_s,
    }


def _serialize_vehicle(
    vehicle: Vehicle, today_stats: dict[str, Any] | None = None
) -> dict[str, Any]:
    stats = today_stats or {}
    return {
        "vehicle_id": vehicle.vehicle_id,
        "name": vehicle.name,
        "status": vehicle.status,
        "last_seq": vehicle.last_seq,
        "last_gps_fix": vehicle.last_gps_fix,
        "last_lat": vehicle.last_lat,
        "last_lng": vehicle.last_lng,
        "last_speed_kmh": round(vehicle.last_speed_kmh or 0.0, 2),
        "last_rssi": vehicle.last_rssi,
        "last_snr": round(vehicle.last_snr, 2) if vehicle.last_snr is not None else None,
        "last_seen_at": to_iso_utc(vehicle.last_seen_at),
        "last_seen_vn": to_vn_str(vehicle.last_seen_at),
        "today_distance_km": round(float(stats.get("distance_km", 0.0)), 3),
        "today_packet_count": int(stats.get("packet_count", 0)),
        "today_avg_speed_kmh": round(float(stats.get("avg_speed_kmh", 0.0)), 2),
    }


def _serialize_log(row: TelemetryLog) -> dict[str, Any]:
    return {
        "id": row.id,
        "vehicle_id": row.vehicle_id,
        "session_tag": row.session_tag,
        "seq": row.seq,
        "received_at": to_iso_utc(row.received_at),
        "received_at_vn": to_vn_str(row.received_at),
        "gps_fix": row.gps_fix,
        "lat": row.lat,
        "lng": row.lng,
        "raw_speed_kmh": round(row.raw_speed_kmh or 0.0, 2),
        "filtered_speed_kmh": round(row.filtered_speed_kmh or 0.0, 2),
        "step_distance_m": round(row.step_distance_m or 0.0, 2),
        "rssi": row.rssi,
        "snr": round(row.snr, 2) if row.snr is not None else None,
        "freq_err": round(row.freq_err, 2) if row.freq_err is not None else 0.0,
        "distance_to_gw_m": (
            round(row.distance_to_gw_m, 2) if row.distance_to_gw_m is not None else None
        ),
        "lost_packets_before": row.lost_packets_before,
    }


def _today_stats_map(
    db: Session, vehicle_id: int | None = None
) -> dict[int, dict[str, Any]]:
    """Return distance (km), packet count, and avg moving speed since 00:00:00 UTC+7."""
    start_utc, end_utc, _ = vn_day_utc_bounds()
    avg_moving_expr = func.avg(
        case(
            (TelemetryLog.filtered_speed_kmh > 3.0, TelemetryLog.filtered_speed_kmh),
            else_=None,
        )
    )
    stmt = (
        select(
            TelemetryLog.vehicle_id,
            func.coalesce(func.sum(TelemetryLog.step_distance_m), 0.0),
            func.count(TelemetryLog.id),
            func.coalesce(avg_moving_expr, 0.0),
        )
        .where(
            TelemetryLog.received_at >= start_utc,
            TelemetryLog.received_at < end_utc,
        )
        .group_by(TelemetryLog.vehicle_id)
    )
    if vehicle_id is not None:
        stmt = stmt.where(TelemetryLog.vehicle_id == vehicle_id)

    rows = db.execute(stmt).all()
    return {
        int(vid): {
            "distance_km": float(total_m) / 1000.0,
            "packet_count": int(pkt_count),
            "avg_speed_kmh": float(avg_spd),
        }
        for vid, total_m, pkt_count, avg_spd in rows
    }


def _mark_offline_vehicles() -> list[dict[str, Any]]:
    """Find active vehicles past offline_timeout_s and mark them OFFLINE."""
    changed_payloads: list[dict[str, Any]] = []
    with SessionLocal() as db:
        cfg = get_or_create_gateway_config(db)
        cutoff = utc_now() - timedelta(seconds=cfg.offline_timeout_s)
        active_vehicles = db.scalars(
            select(Vehicle).where(Vehicle.status != "OFFLINE")
        ).all()

        expired: list[Vehicle] = []
        for vehicle in active_vehicles:
            last_seen = ensure_utc(vehicle.last_seen_at)
            if last_seen is not None and last_seen < cutoff:
                vehicle.status = "OFFLINE"
                vehicle.last_speed_kmh = 0.0
                expired.append(vehicle)

        if not expired:
            return changed_payloads

        db.commit()
        stats_map = _today_stats_map(db)
        for vehicle in expired:
            db.refresh(vehicle)
            changed_payloads.append(
                _serialize_vehicle(vehicle, stats_map.get(vehicle.vehicle_id))
            )
    return changed_payloads


async def offline_monitor_loop() -> None:
    """Periodic background task checking vehicle timeouts every 5 seconds."""
    while True:
        try:
            await asyncio.sleep(5)
            expired_vehicles = await asyncio.to_thread(_mark_offline_vehicles)
            for vehicle_dict in expired_vehicles:
                await ws_manager.broadcast_json(
                    {"type": "vehicle_status", "vehicle": vehicle_dict}
                )
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.exception("Lỗi tác vụ kiểm tra xe mất tín hiệu: %s", exc)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    monitor_task = asyncio.create_task(offline_monitor_loop())
    try:
        yield
    finally:
        monitor_task.cancel()
        try:
            await monitor_task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="Hệ thống Theo dõi Phương tiện & Phân tích Tín hiệu LoRa",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_index() -> FileResponse:
    index_path = FRONTEND_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Không tìm thấy trang chính")
    return FileResponse(str(index_path), headers={"Cache-Control": "no-store"})


@app.get("/admin", include_in_schema=False)
def serve_admin() -> FileResponse:
    admin_path = FRONTEND_DIR / "admin.html"
    if not admin_path.exists():
        raise HTTPException(status_code=404, detail="Không tìm thấy trang quản trị")
    return FileResponse(str(admin_path), headers={"Cache-Control": "no-store"})


@app.get("/health")
def health_check(db: Session = Depends(get_db)) -> dict[str, str]:
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Lỗi kết nối cơ sở dữ liệu: {exc}",
        ) from exc
    return {"status": "ok", "db": "sqlite" if IS_SQLITE else "postgresql"}


@app.get("/api/device/ping")
def device_ping(_: str = Depends(verify_api_key)) -> dict[str, Any]:
    return {
        "ok": True,
        "service": "lora-web-tracker",
        "server_time_utc": to_iso_utc(utc_now()),
    }


def _ingest_single_packet(
    db: Session,
    payload: TelemetryIn,
    gw_cfg: GatewayConfig,
) -> tuple[Vehicle, TelemetryLog]:
    """Process one telemetry packet and stage Vehicle + TelemetryLog changes in db."""
    now_utc = utc_now()
    gps_fix = 1 if payload.gps_fix > 0 else 0
    freq_err = float(payload.freq_err) if payload.freq_err is not None else 0.0

    vehicle = db.get(Vehicle, payload.vehicle_id)
    is_new = vehicle is None
    if vehicle is None:
        vehicle = Vehicle(
            vehicle_id=payload.vehicle_id,
            name=f"Xe {payload.vehicle_id}",
            status="STOPPED",
            last_seq=None,
            last_gps_fix=0,
            last_lat=None,
            last_lng=None,
            last_speed_kmh=0.0,
            last_rssi=None,
            last_snr=None,
            last_seen_at=now_utc,
        )
        db.add(vehicle)

    lost_packets_before = compute_lost_packets(
        payload.seq, None if is_new else vehicle.last_seq
    )

    if gps_fix == 0:
        # Preserve valid coordinates when GPS fix is unavailable.
        step_distance_m = 0.0
        raw_speed_kmh = 0.0
        filtered_speed_kmh = round(
            0.0 if (is_new or vehicle.status == "OFFLINE") else (vehicle.last_speed_kmh or 0.0),
            2,
        )
        distance_to_gw_m = None

        vehicle.last_seen_at = now_utc
        vehicle.last_rssi = payload.rssi
        vehicle.last_snr = payload.snr
        vehicle.last_seq = payload.seq
        vehicle.last_gps_fix = 0
        if vehicle.status == "OFFLINE":
            vehicle.status = "STOPPED"
            vehicle.last_speed_kmh = 0.0
    else:
        prev_fix_log = db.scalar(
            select(TelemetryLog)
            .where(
                TelemetryLog.vehicle_id == payload.vehicle_id,
                TelemetryLog.gps_fix == 1,
            )
            .order_by(TelemetryLog.received_at.desc(), TelemetryLog.id.desc())
            .limit(1)
        )

        prev_lat: float | None = None
        prev_lng: float | None = None
        prev_time: datetime | None = None
        if prev_fix_log is not None:
            prev_lat = prev_fix_log.lat
            prev_lng = prev_fix_log.lng
            prev_time = ensure_utc(prev_fix_log.received_at)
        elif not is_new and vehicle.last_lat is not None and vehicle.last_lng is not None:
            prev_lat = vehicle.last_lat
            prev_lng = vehicle.last_lng
            prev_time = ensure_utc(vehicle.last_seen_at)

        dt_seconds = (now_utc - prev_time).total_seconds() if prev_time is not None else None
        prev_speed = (
            0.0 if (is_new or vehicle.status == "OFFLINE") else (vehicle.last_speed_kmh or 0.0)
        )

        motion = process_gps_motion(
            lat=payload.lat,
            lng=payload.lng,
            prev_lat=prev_lat,
            prev_lng=prev_lng,
            dt_seconds=dt_seconds,
            prev_speed_kmh=prev_speed,
            gw_lat=gw_cfg.gw_lat,
            gw_lng=gw_cfg.gw_lng,
        )

        step_distance_m = motion.step_distance_m
        raw_speed_kmh = motion.raw_speed_kmh
        filtered_speed_kmh = motion.filtered_speed_kmh
        distance_to_gw_m = motion.distance_to_gw_m

        vehicle.last_seq = payload.seq
        vehicle.last_gps_fix = 1
        vehicle.last_lat = payload.lat
        vehicle.last_lng = payload.lng
        vehicle.last_speed_kmh = filtered_speed_kmh
        vehicle.last_rssi = payload.rssi
        vehicle.last_snr = payload.snr
        vehicle.last_seen_at = now_utc
        vehicle.status = motion.status

    log_row = TelemetryLog(
        vehicle_id=payload.vehicle_id,
        session_tag=gw_cfg.session_tag,
        seq=payload.seq,
        received_at=now_utc,
        gps_fix=gps_fix,
        lat=payload.lat,
        lng=payload.lng,
        raw_speed_kmh=raw_speed_kmh,
        filtered_speed_kmh=filtered_speed_kmh,
        step_distance_m=step_distance_m,
        rssi=payload.rssi,
        snr=payload.snr,
        freq_err=freq_err,
        distance_to_gw_m=distance_to_gw_m,
        lost_packets_before=lost_packets_before,
    )
    db.add(log_row)
    db.flush()
    return vehicle, log_row


@app.post("/api/telemetry")
async def ingest_telemetry(
    payload: TelemetryIn,
    _: str = Depends(verify_api_key),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    gw_cfg = get_or_create_gateway_config(db)
    try:
        vehicle, log_row = _ingest_single_packet(db, payload, gw_cfg)
        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(vehicle)
    db.refresh(log_row)

    stats_map = _today_stats_map(db, vehicle_id=payload.vehicle_id)
    vehicle_dict = _serialize_vehicle(vehicle, stats_map.get(payload.vehicle_id))
    log_dict = _serialize_log(log_row)

    await ws_manager.broadcast_json(
        {
            "type": "telemetry",
            "vehicle": vehicle_dict,
            "log": log_dict,
        }
    )

    return {"ok": True, "id": log_row.id}


@app.post("/api/telemetry/batch")
async def ingest_telemetry_batch(
    payload: TelemetryBatchIn,
    _: str = Depends(verify_api_key),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if not payload.packets:
        return {"ok": True, "count": 0, "ids": []}

    gw_cfg = get_or_create_gateway_config(db)
    ids: list[int] = []
    latest_by_vehicle: dict[int, tuple[Vehicle, TelemetryLog]] = {}

    try:
        for packet in payload.packets:
            vehicle, log_row = _ingest_single_packet(db, packet, gw_cfg)
            ids.append(log_row.id)
            latest_by_vehicle[vehicle.vehicle_id] = (vehicle, log_row)
        db.commit()
    except Exception:
        db.rollback()
        raise

    only_vid = next(iter(latest_by_vehicle)) if len(latest_by_vehicle) == 1 else None
    stats_map = _today_stats_map(db, vehicle_id=only_vid)
    for vid, (vehicle, log_row) in latest_by_vehicle.items():
        db.refresh(vehicle)
        db.refresh(log_row)
        await ws_manager.broadcast_json(
            {
                "type": "telemetry",
                "vehicle": _serialize_vehicle(vehicle, stats_map.get(vid)),
                "log": _serialize_log(log_row),
            }
        )

    return {"ok": True, "count": len(ids), "ids": ids}


@app.get("/api/vehicles")
def list_vehicles(db: Session = Depends(get_db)) -> dict[str, Any]:
    vehicles = db.scalars(select(Vehicle).order_by(Vehicle.vehicle_id.asc())).all()
    stats_map = _today_stats_map(db)
    _, _, vn_date = vn_day_utc_bounds()
    return {
        "vehicles": [
            _serialize_vehicle(v, stats_map.get(v.vehicle_id)) for v in vehicles
        ],
        "vn_date": vn_date,
        "server_time_utc": to_iso_utc(utc_now()),
    }


@app.get("/api/history")
def get_vehicle_history(
    vehicle_id: int = Query(..., description="Mã phương tiện"),
    date: str | None = Query(default=None, description="Ngày theo múi giờ Việt Nam (YYYY-MM-DD)"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        start_utc, end_utc, resolved_date = vn_day_utc_bounds(date)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Định dạng ngày không hợp lệ, yêu cầu YYYY-MM-DD",
        ) from exc

    rows = db.scalars(
        select(TelemetryLog)
        .where(
            TelemetryLog.vehicle_id == vehicle_id,
            TelemetryLog.gps_fix == 1,
            TelemetryLog.received_at >= start_utc,
            TelemetryLog.received_at < end_utc,
        )
        .order_by(TelemetryLog.received_at.asc(), TelemetryLog.id.asc())
    ).all()

    total_packets_day = int(
        db.scalar(
            select(func.count(TelemetryLog.id)).where(
                TelemetryLog.vehicle_id == vehicle_id,
                TelemetryLog.received_at >= start_utc,
                TelemetryLog.received_at < end_utc,
            )
        )
        or 0
    )

    total_distance_km = round(sum(r.step_distance_m or 0.0 for r in rows) / 1000.0, 3)
    max_speed_kmh = round(max((r.filtered_speed_kmh or 0.0 for r in rows), default=0.0), 2)
    moving_speeds = [
        float(r.filtered_speed_kmh)
        for r in rows
        if (r.filtered_speed_kmh or 0.0) > 3.0
    ]
    if moving_speeds:
        avg_speed_kmh = round(sum(moving_speeds) / len(moving_speeds), 2)
    elif rows:
        avg_speed_kmh = round(
            sum(float(r.filtered_speed_kmh or 0.0) for r in rows) / len(rows), 2
        )
    else:
        avg_speed_kmh = 0.0

    points = [
        {
            "id": r.id,
            "seq": r.seq,
            "gps_fix": r.gps_fix,
            "lat": r.lat,
            "lng": r.lng,
            "raw_speed_kmh": round(r.raw_speed_kmh or 0.0, 2),
            "filtered_speed_kmh": round(r.filtered_speed_kmh or 0.0, 2),
            "step_distance_m": round(r.step_distance_m or 0.0, 2),
            "rssi": r.rssi,
            "snr": round(r.snr, 2) if r.snr is not None else None,
            "freq_err": round(r.freq_err, 2) if r.freq_err is not None else 0.0,
            "distance_to_gw_m": (
                round(r.distance_to_gw_m, 2) if r.distance_to_gw_m is not None else None
            ),
            "lost_packets_before": r.lost_packets_before,
            "received_at": to_iso_utc(r.received_at),
            "received_at_vn": to_vn_str(r.received_at),
        }
        for r in rows
    ]

    return {
        "vehicle_id": vehicle_id,
        "date": resolved_date,
        "point_count": len(points),
        "total_packets_day": total_packets_day,
        "total_distance_km": total_distance_km,
        "max_speed_kmh": max_speed_kmh,
        "avg_speed_kmh": avg_speed_kmh,
        "points": points,
    }


@app.get("/api/gateway-location")
def get_gateway_location(db: Session = Depends(get_db)) -> dict[str, Any]:
    cfg = get_or_create_gateway_config(db)
    return _serialize_gateway_config(cfg)


@app.post("/api/admin/login")
def admin_login(_: str = Depends(verify_admin_password)) -> dict[str, Any]:
    return {"authenticated": True, "message": "Đăng nhập thành công"}


@app.get("/api/admin/summary")
def admin_summary(
    session_tag: str | None = Query(default=None),
    _: str = Depends(verify_admin_password),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    cfg = get_or_create_gateway_config(db)
    session_filter = session_tag.strip() if session_tag and session_tag.strip() else None
    _sync_registered_sessions(db, cfg)

    registered_tags = set(
        db.scalars(select(MeasurementSession.session_tag)).all()
    )
    log_tags = set(
        db.scalars(select(TelemetryLog.session_tag).distinct()).all()
    )
    distinct_sessions = sorted(
        {tag for tag in (registered_tags | log_tags | {cfg.session_tag}) if tag}
    )

    stmt = (
        select(
            TelemetryLog.vehicle_id,
            func.count(TelemetryLog.id).label("received_packets"),
            func.coalesce(func.sum(TelemetryLog.lost_packets_before), 0).label("lost_packets"),
            func.min(TelemetryLog.rssi).label("rssi_min"),
            func.avg(TelemetryLog.rssi).label("rssi_avg"),
            func.max(TelemetryLog.rssi).label("rssi_max"),
            func.avg(TelemetryLog.snr).label("snr_avg"),
            func.max(TelemetryLog.distance_to_gw_m).label("max_distance_to_gw_m"),
            func.max(TelemetryLog.received_at).label("last_received_at"),
        )
        .group_by(TelemetryLog.vehicle_id)
        .order_by(TelemetryLog.vehicle_id.asc())
    )
    if session_filter is not None:
        stmt = stmt.where(TelemetryLog.session_tag == session_filter)

    agg_rows = db.execute(stmt).all()

    nodes: list[dict[str, Any]] = []
    total_received = 0
    total_lost = 0

    for row in agg_rows:
        received = int(row.received_packets or 0)
        lost = int(row.lost_packets or 0)
        expected = received + lost
        plr = round((lost / expected) * 100.0, 2) if expected > 0 else 0.0

        total_received += received
        total_lost += lost

        nodes.append(
            {
                "vehicle_id": int(row.vehicle_id),
                "received_packets": received,
                "lost_packets": lost,
                "plr_percent": plr,
                "rssi_min": int(row.rssi_min) if row.rssi_min is not None else None,
                "rssi_avg": round(float(row.rssi_avg), 2) if row.rssi_avg is not None else None,
                "rssi_max": int(row.rssi_max) if row.rssi_max is not None else None,
                "snr_avg": round(float(row.snr_avg), 2) if row.snr_avg is not None else None,
                "max_distance_to_gw_m": (
                    round(float(row.max_distance_to_gw_m), 2)
                    if row.max_distance_to_gw_m is not None
                    else None
                ),
                "last_received_vn": to_vn_str(row.last_received_at),
            }
        )

    total_expected = total_received + total_lost
    overall_plr = round((total_lost / total_expected) * 100.0, 2) if total_expected > 0 else 0.0

    return {
        "session_tag": session_filter or "ALL",
        "active_session_tag": cfg.session_tag,
        "available_sessions": distinct_sessions,
        "totals": {
            "node_count": len(nodes),
            "received_packets": total_received,
            "lost_packets": total_lost,
            "plr_percent": overall_plr,
        },
        "nodes": nodes,
    }


@app.get("/api/admin/logs")
def admin_logs(
    session_tag: str | None = Query(default=None),
    vehicle_id: int | None = Query(default=None),
    date: str | None = Query(default=None, description="Ngày theo múi giờ Việt Nam (YYYY-MM-DD)"),
    limit: int = Query(default=200, ge=1, le=2000),
    _: str = Depends(verify_admin_password),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(TelemetryLog)
    if session_tag and session_tag.strip():
        stmt = stmt.where(TelemetryLog.session_tag == session_tag.strip())
    if vehicle_id is not None:
        stmt = stmt.where(TelemetryLog.vehicle_id == vehicle_id)
    if date and date.strip():
        try:
            start_utc, end_utc, _ = vn_day_utc_bounds(date)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Định dạng ngày không hợp lệ, yêu cầu YYYY-MM-DD",
            ) from exc
        stmt = stmt.where(
            TelemetryLog.received_at >= start_utc,
            TelemetryLog.received_at < end_utc,
        )

    stmt = stmt.order_by(TelemetryLog.received_at.desc(), TelemetryLog.id.desc()).limit(limit)
    rows = db.scalars(stmt).all()
    return {
        "count": len(rows),
        "logs": [_serialize_log(r) for r in rows],
    }


@app.get("/api/admin/sessions")
def admin_list_sessions(
    _: str = Depends(verify_admin_password),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    cfg = get_or_create_gateway_config(db)
    _sync_registered_sessions(db, cfg)

    count_rows = db.execute(
        select(
            TelemetryLog.session_tag,
            func.count(TelemetryLog.id),
        ).group_by(TelemetryLog.session_tag)
    ).all()
    count_map = {str(tag): int(cnt) for tag, cnt in count_rows}

    session_rows = db.scalars(
        select(MeasurementSession).order_by(MeasurementSession.session_tag.asc())
    ).all()
    sessions = [
        {
            "session_tag": row.session_tag,
            "sf": row.sf,
            "packet_count": count_map.get(row.session_tag, 0),
            "is_active": row.session_tag == cfg.session_tag,
            "created_at_vn": to_vn_str(row.created_at),
        }
        for row in session_rows
    ]
    return {
        "active_session_tag": cfg.session_tag,
        "active_sf": cfg.sf,
        "sessions": sessions,
    }


@app.post("/api/admin/sessions")
async def admin_create_session(
    payload: SessionCreate,
    _: str = Depends(verify_admin_password),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    tag = _validate_session_tag(payload.session_tag)
    cfg = get_or_create_gateway_config(db)

    session_row = db.get(MeasurementSession, tag)
    if session_row is None:
        session_row = MeasurementSession(session_tag=tag, sf=payload.sf, created_at=utc_now())
        db.add(session_row)
    else:
        session_row.sf = payload.sf
    db.commit()
    db.refresh(session_row)

    if payload.activate:
        cfg.session_tag = tag
        cfg.sf = payload.sf
        db.commit()
        db.refresh(cfg)
        await ws_manager.broadcast_json(
            {"type": "gateway_config", "config": _serialize_gateway_config(cfg)}
        )

    return {
        "ok": True,
        "session_tag": session_row.session_tag,
        "sf": session_row.sf,
        "active_session_tag": cfg.session_tag,
    }


@app.put("/api/admin/sessions/{session_tag}")
async def admin_update_session(
    session_tag: str,
    payload: SessionUpdate,
    _: str = Depends(verify_admin_password),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    old_tag = _validate_session_tag(session_tag)
    new_tag = _validate_session_tag(payload.new_session_tag)
    cfg = get_or_create_gateway_config(db)
    _sync_registered_sessions(db, cfg)

    old_row = db.get(MeasurementSession, old_tag)
    if old_row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy phiên đo '{old_tag}'",
        )

    updated_logs = 0
    broadcast_cfg = False

    if new_tag != old_tag:
        if db.get(MeasurementSession, new_tag) is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Phiên đo '{new_tag}' đã tồn tại",
            )
        upd_res = db.execute(
            update(TelemetryLog)
            .where(TelemetryLog.session_tag == old_tag)
            .values(session_tag=new_tag)
        )
        updated_logs = int(upd_res.rowcount or 0)
        new_row = MeasurementSession(
            session_tag=new_tag,
            sf=payload.sf,
            created_at=old_row.created_at,
        )
        db.add(new_row)
        db.delete(old_row)

        if cfg.session_tag == old_tag:
            cfg.session_tag = new_tag
            cfg.sf = payload.sf
            broadcast_cfg = True
    else:
        old_row.sf = payload.sf
        if cfg.session_tag == old_tag:
            cfg.sf = payload.sf
            broadcast_cfg = True

    db.commit()
    db.refresh(cfg)

    if broadcast_cfg:
        await ws_manager.broadcast_json(
            {"type": "gateway_config", "config": _serialize_gateway_config(cfg)}
        )

    return {
        "ok": True,
        "old_session_tag": old_tag,
        "session_tag": new_tag,
        "sf": payload.sf,
        "updated_logs": updated_logs,
        "active_session_tag": cfg.session_tag,
    }


@app.put("/api/admin/sessions/{session_tag}/activate")
async def admin_activate_session(
    session_tag: str,
    _: str = Depends(verify_admin_password),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    tag = _validate_session_tag(session_tag)
    cfg = get_or_create_gateway_config(db)
    session_row = ensure_session_exists(db, tag, cfg.sf)

    cfg.session_tag = session_row.session_tag
    cfg.sf = session_row.sf
    db.commit()
    db.refresh(cfg)

    await ws_manager.broadcast_json(
        {"type": "gateway_config", "config": _serialize_gateway_config(cfg)}
    )
    return {
        "ok": True,
        "active_session_tag": cfg.session_tag,
        "sf": cfg.sf,
    }


@app.delete("/api/admin/sessions/{session_tag}")
async def admin_delete_session(
    session_tag: str,
    _: str = Depends(verify_admin_password),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    tag = _validate_session_tag(session_tag)
    cfg = get_or_create_gateway_config(db)

    session_row = db.get(MeasurementSession, tag)
    del_logs_res = db.execute(
        delete(TelemetryLog).where(TelemetryLog.session_tag == tag)
    )
    deleted_logs = int(del_logs_res.rowcount or 0)

    if session_row is None and deleted_logs == 0 and cfg.session_tag != tag:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy phiên đo '{tag}'",
        )

    if session_row is not None:
        db.delete(session_row)
    db.commit()

    switched_active = False
    if cfg.session_tag == tag:
        fallback = db.scalar(
            select(MeasurementSession)
            .order_by(
                MeasurementSession.created_at.desc(),
                MeasurementSession.session_tag.asc(),
            )
            .limit(1)
        )
        if fallback is None:
            fallback = ensure_session_exists(db, "SF7_Test1", 7)
        cfg.session_tag = fallback.session_tag
        cfg.sf = fallback.sf
        db.commit()
        db.refresh(cfg)
        switched_active = True

    if switched_active:
        await ws_manager.broadcast_json(
            {"type": "gateway_config", "config": _serialize_gateway_config(cfg)}
        )

    return {
        "ok": True,
        "deleted_session": tag,
        "deleted_logs": deleted_logs,
        "active_session_tag": cfg.session_tag,
    }


@app.get("/api/admin/config")
def admin_get_config(
    _: str = Depends(verify_admin_password),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    cfg = get_or_create_gateway_config(db)
    return _serialize_gateway_config(cfg)


@app.put("/api/admin/config")
async def admin_update_config(
    payload: GatewayConfigUpdate,
    _: str = Depends(verify_admin_password),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    cfg = get_or_create_gateway_config(db)
    cfg.gw_lat = payload.gw_lat
    cfg.gw_lng = payload.gw_lng
    cfg.session_tag = payload.session_tag.strip()
    cfg.sf = payload.sf
    cfg.bw_khz = payload.bw_khz
    cfg.offline_timeout_s = payload.offline_timeout_s

    db.commit()
    db.refresh(cfg)
    config_dict = _serialize_gateway_config(cfg)

    await ws_manager.broadcast_json({"type": "gateway_config", "config": config_dict})
    return config_dict


@app.get("/api/admin/export.csv")
def admin_export_csv(
    session_tag: str | None = Query(default=None),
    date: str | None = Query(default=None, description="Ngày theo múi giờ Việt Nam (YYYY-MM-DD)"),
    _: str = Depends(verify_admin_password),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    session_filter = session_tag.strip() if session_tag and session_tag.strip() else None
    resolved_date: str | None = None
    stmt = select(TelemetryLog)
    if session_filter is not None:
        stmt = stmt.where(TelemetryLog.session_tag == session_filter)
    if date and date.strip():
        try:
            start_utc, end_utc, resolved_date = vn_day_utc_bounds(date)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Định dạng ngày không hợp lệ, yêu cầu YYYY-MM-DD",
            ) from exc
        stmt = stmt.where(
            TelemetryLog.received_at >= start_utc,
            TelemetryLog.received_at < end_utc,
        )
    stmt = stmt.order_by(TelemetryLog.received_at.asc(), TelemetryLog.id.asc())
    rows = db.scalars(stmt).all()

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "id",
            "vehicle_id",
            "session_tag",
            "seq",
            "received_at_utc",
            "received_at_vn",
            "gps_fix",
            "lat",
            "lng",
            "raw_speed_kmh",
            "filtered_speed_kmh",
            "step_distance_m",
            "rssi",
            "snr",
            "freq_err",
            "distance_to_gw_m",
            "lost_packets_before",
        ]
    )
    for r in rows:
        writer.writerow(
            [
                r.id,
                r.vehicle_id,
                r.session_tag,
                r.seq,
                to_iso_utc(r.received_at),
                to_vn_str(r.received_at),
                r.gps_fix,
                r.lat,
                r.lng,
                round(r.raw_speed_kmh or 0.0, 2),
                round(r.filtered_speed_kmh or 0.0, 2),
                round(r.step_distance_m or 0.0, 2),
                r.rssi,
                round(r.snr, 2) if r.snr is not None else "",
                round(r.freq_err, 2) if r.freq_err is not None else 0.0,
                round(r.distance_to_gw_m, 2) if r.distance_to_gw_m is not None else "",
                r.lost_packets_before,
            ]
        )

    safe_tag = re.sub(r"[^A-Za-z0-9_.-]+", "_", session_filter) if session_filter else "all_sessions"
    date_suffix = f"_{resolved_date}" if resolved_date else ""
    filename = f"lora_telemetry_{safe_tag}{date_suffix}.csv"
    csv_with_bom = "\ufeff" + buffer.getvalue()
    return StreamingResponse(
        iter([csv_with_bom]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    await ws_manager.connect(websocket)
    try:
        while True:
            msg = await websocket.receive_text()
            if msg == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        await ws_manager.disconnect(websocket)
    except Exception:
        await ws_manager.disconnect(websocket)
