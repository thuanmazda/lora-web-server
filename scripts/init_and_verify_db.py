"""Khởi tạo schema và kiểm tra kết nối/đọc-ghi cơ sở dữ liệu (SQLite / PostgreSQL)."""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

SYNTHETIC_VEHICLE_ID = 99999
REQUIRED_TABLES = ("vehicles", "telemetry_logs", "gateway_config")


def _configure_console_utf8() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def mask_database_url(raw_url: str) -> str:
    """Ẩn mật khẩu trong chuỗi kết nối DB trước khi in ra màn hình."""
    try:
        from sqlalchemy.engine.url import make_url

        return make_url(raw_url).render_as_string(hide_password=True)
    except Exception:
        return re.sub(r"(://[^:/\s]+:)([^@/\s]+)(@)", r"\1***\3", raw_url)


def main() -> int:
    _configure_console_utf8()

    parser = argparse.ArgumentParser(
        description="Khởi tạo bảng, kiểm tra cột freq_err và kiểm thử đọc/ghi DB cho LoRa Web Tracker."
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="Chuỗi kết nối DB tùy chọn (mặc định đọc từ .env / biến môi trường DATABASE_URL).",
    )
    args = parser.parse_args()

    if args.database_url and args.database_url.strip():
        os.environ["DATABASE_URL"] = args.database_url.strip()

    from sqlalchemy import delete, func, inspect, select, text

    from backend.config import DATABASE_URL, IS_SQLITE, utc_now
    from backend.database import (
        GatewayConfig,
        SessionLocal,
        TelemetryLog,
        Vehicle,
        engine,
        init_db,
    )

    db_kind = "SQLite" if IS_SQLITE else "PostgreSQL"
    masked_url = mask_database_url(DATABASE_URL)

    print("=== KHỞI TẠO & KIỂM TRA CƠ SỞ DỮ LIỆU LORA WEB TRACKER ===", flush=True)
    print(f"[INFO] Loại DB : {db_kind}", flush=True)
    print(f"[INFO] Kết nối : {masked_url}", flush=True)

    try:
        # 1. Khởi tạo bảng, tự động thêm cột freq_err nếu thiếu, và tạo gateway_config mặc định
        init_db()
        print("[OK] Đã chạy init_db() (tạo bảng, kiểm tra migration freq_err, seed gateway_config).", flush=True)

        # 2. Kiểm tra kết nối SELECT 1
        with engine.connect() as conn:
            ping_val = conn.execute(text("SELECT 1")).scalar()
        if ping_val != 1:
            raise RuntimeError(f"Kết quả SELECT 1 không hợp lệ: {ping_val!r}")
        print("[OK] Kiểm tra kết nối SELECT 1 thành công.", flush=True)

        # 3. Kiểm tra đầy đủ bảng và cột freq_err
        inspector = inspect(engine)
        existing_tables = set(inspector.get_table_names())
        missing_tables = [t for t in REQUIRED_TABLES if t not in existing_tables]
        if missing_tables:
            raise RuntimeError(f"Thiếu bảng bắt buộc trong DB: {', '.join(missing_tables)}")

        telemetry_cols = {col["name"] for col in inspector.get_columns("telemetry_logs")}
        if "freq_err" not in telemetry_cols:
            raise RuntimeError("Thiếu cột 'freq_err' trong bảng telemetry_logs.")

        with SessionLocal() as db:
            gw_cfg = db.get(GatewayConfig, 1)
            if gw_cfg is None:
                raise RuntimeError("Không tìm thấy cấu hình mặc định gateway_config (id=1).")
            print(
                f"[OK] Đủ bảng ({', '.join(REQUIRED_TABLES)}), có cột 'freq_err', "
                f"gateway_config id=1 (session={gw_cfg.session_tag}, SF{gw_cfg.sf}, BW={gw_cfg.bw_khz}kHz).",
                flush=True,
            )

        # 4. Kiểm thử ghi / đọc / xóa khép kín với vehicle_id=99999
        now_utc = utc_now()
        test_freq_err = -1234.5
        inserted_log_id: int | None = None

        with SessionLocal() as db:
            try:
                # Dọn dẹp nếu có dữ liệu thử nghiệm cũ của riêng vehicle_id=99999
                db.execute(
                    delete(TelemetryLog).where(TelemetryLog.vehicle_id == SYNTHETIC_VEHICLE_ID)
                )
                db.execute(
                    delete(Vehicle).where(Vehicle.vehicle_id == SYNTHETIC_VEHICLE_ID)
                )
                db.commit()

                test_vehicle = Vehicle(
                    vehicle_id=SYNTHETIC_VEHICLE_ID,
                    name=f"Xe kiểm thử {SYNTHETIC_VEHICLE_ID}",
                    status="STOPPED",
                    last_seq=1,
                    last_gps_fix=1,
                    last_lat=10.80375,
                    last_lng=106.70355,
                    last_speed_kmh=0.0,
                    last_rssi=-85,
                    last_snr=8.5,
                    last_seen_at=now_utc,
                )
                test_log = TelemetryLog(
                    vehicle_id=SYNTHETIC_VEHICLE_ID,
                    session_tag="__db_verify__",
                    seq=1,
                    received_at=now_utc,
                    gps_fix=1,
                    lat=10.80375,
                    lng=106.70355,
                    raw_speed_kmh=0.0,
                    filtered_speed_kmh=0.0,
                    step_distance_m=0.0,
                    rssi=-85,
                    snr=8.5,
                    freq_err=test_freq_err,
                    distance_to_gw_m=0.0,
                    lost_packets_before=0,
                )
                db.add(test_vehicle)
                db.add(test_log)
                db.commit()
                db.refresh(test_log)
                inserted_log_id = test_log.id

                # Đọc lại để xác nhận dữ liệu
                fetched_vehicle = db.get(Vehicle, SYNTHETIC_VEHICLE_ID)
                fetched_log = db.get(TelemetryLog, inserted_log_id)
                if fetched_vehicle is None or fetched_log is None:
                    raise RuntimeError("Không đọc lại được bản ghi kiểm thử vừa ghi.")
                if fetched_log.freq_err != test_freq_err:
                    raise RuntimeError(
                        f"Giá trị freq_err đọc lại không khớp: {fetched_log.freq_err!r} != {test_freq_err!r}"
                    )
                print(
                    f"[OK] Kiểm thử ghi/đọc thành công (vehicle_id={SYNTHETIC_VEHICLE_ID}, "
                    f"log_id={inserted_log_id}, freq_err={fetched_log.freq_err} Hz).",
                    flush=True,
                )
            finally:
                # Luôn dọn sạch dữ liệu giả lập vehicle_id=99999 ngay lập tức
                db.rollback()
                db.execute(
                    delete(TelemetryLog).where(TelemetryLog.vehicle_id == SYNTHETIC_VEHICLE_ID)
                )
                db.execute(
                    delete(Vehicle).where(Vehicle.vehicle_id == SYNTHETIC_VEHICLE_ID)
                )
                db.commit()

                remaining_v = db.scalar(
                    select(func.count(Vehicle.vehicle_id)).where(
                        Vehicle.vehicle_id == SYNTHETIC_VEHICLE_ID
                    )
                )
                remaining_l = db.scalar(
                    select(func.count(TelemetryLog.id)).where(
                        TelemetryLog.vehicle_id == SYNTHETIC_VEHICLE_ID
                    )
                )
                if remaining_v or remaining_l:
                    print(
                        f"[CẢNH BÁO] Còn sót dữ liệu giả lập {SYNTHETIC_VEHICLE_ID}: "
                        f"vehicles={remaining_v}, logs={remaining_l}",
                        file=sys.stderr,
                        flush=True,
                    )
                else:
                    print(
                        f"[OK] Đã dọn sạch dữ liệu giả lập vehicle_id={SYNTHETIC_VEHICLE_ID}.",
                        flush=True,
                    )

        print("[HOÀN TẤT] Cơ sở dữ liệu sẵn sàng hoạt động!", flush=True)
        return 0
    except Exception as exc:
        print(f"[LỖI] Kiểm tra cơ sở dữ liệu thất bại: {exc}", file=sys.stderr, flush=True)
        return 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
