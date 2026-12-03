"""Simulated LoRa vehicle telemetry sender supporting 5 real-world scenarios and continuous loop."""

from __future__ import annotations

import argparse
import math
import os
import random
import time
from typing import Any

import requests

DEFAULT_GW_LAT = 10.803750
DEFAULT_GW_LNG = 106.703550
LOOP_CENTER_LAT = 10.805150
LOOP_CENTER_LNG = 106.704950
LOOP_RADIUS_M = 185.0


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute geodesic distance in meters between two lat/lng coordinates."""
    r = 6_371_000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    return r * 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def point_on_loop(theta: float) -> tuple[float, float]:
    """Return (lat, lng) on a curved circular route near Ho Chi Minh City."""
    meters_per_deg_lat = 111_132.0
    meters_per_deg_lng = 111_320.0 * math.cos(math.radians(LOOP_CENTER_LAT))
    lat = LOOP_CENTER_LAT + (LOOP_RADIUS_M * math.sin(theta)) / meters_per_deg_lat
    lng = LOOP_CENTER_LNG + (LOOP_RADIUS_M * math.cos(theta)) / meters_per_deg_lng
    return round(lat, 6), round(lng, 6)


def offset_meters(lat: float, lng: float, north_m: float, east_m: float) -> tuple[float, float]:
    """Offset a lat/lng coordinate by small meter deltas for jitter simulation."""
    meters_per_deg_lat = 111_132.0
    meters_per_deg_lng = 111_320.0 * math.cos(math.radians(lat))
    new_lat = lat + north_m / meters_per_deg_lat
    new_lng = lng + east_m / meters_per_deg_lng
    return round(new_lat, 6), round(new_lng, 6)


def estimate_rf_metrics(lat: float, lng: float) -> tuple[int, float, float]:
    """Simulate distance-dependent RSSI and SNR relative to default gateway."""
    dist_m = max(10.0, haversine_m(lat, lng, DEFAULT_GW_LAT, DEFAULT_GW_LNG))
    rssi_float = -65.0 - 22.0 * math.log10(dist_m / 10.0) + random.uniform(-2.0, 2.0)
    rssi = int(round(max(-125.0, min(-45.0, rssi_float))))
    snr = round(
        max(-12.0, min(12.0, 11.5 - (abs(rssi) - 65.0) * 0.14 + random.uniform(-0.6, 0.6))),
        2,
    )
    return rssi, snr, round(dist_m, 2)


def _send_packet(
    session: requests.Session,
    endpoint: str,
    payload: dict[str, Any],
    timeout: float,
    label: str,
) -> bool:
    try:
        resp = session.post(endpoint, json=payload, timeout=timeout)
        if 200 <= resp.status_code < 300:
            try:
                body = resp.json()
            except ValueError:
                body = {}
            if not isinstance(body, dict):
                body = {}
            v = body.get("vehicle") or {}
            log_item = body.get("log") or {}
            if v or log_item:
                print(
                    f"[{label}] seq={payload['seq']} | fix={payload['gps_fix']} | "
                    f"mất={log_item.get('lost_packets_before', 0)} | "
                    f"({payload['lat']:.6f}, {payload['lng']:.6f}) | "
                    f"rssi={payload['rssi']}dBm snr={payload['snr']}dB | "
                    f"status={v.get('status')} speed={v.get('last_speed_kmh', 0)} km/h",
                    flush=True,
                )
            else:
                print(
                    f"[{label}] OK id={body.get('id', '--')} | seq={payload['seq']} | "
                    f"fix={payload['gps_fix']} | ({payload['lat']:.6f}, {payload['lng']:.6f}) | "
                    f"rssi={payload['rssi']}dBm snr={payload['snr']}dB",
                    flush=True,
                )
            return True
        print(f"[CẢNH BÁO] HTTP {resp.status_code}: {resp.text[:200]}", flush=True)
    except requests.RequestException as exc:
        print(f"[CẢNH BÁO] Lỗi gửi gói tin: {exc}", flush=True)
    return False


def run_scenarios(
    base_url: str,
    api_key: str,
    vehicle_id: int,
    interval: float,
    timeout: float,
    wait_offline: bool,
) -> None:
    """Execute 5 real-world telemetry test scenarios sequentially."""
    base = base_url.rstrip("/")
    endpoint = f"{base}/api/telemetry"
    session = requests.Session()
    session.headers.update({"X-API-Key": api_key, "Content-Type": "application/json"})

    # Keep target speed ~30.6 km/h for any interval (e.g. 2s -> 17m, 15s -> 127m).
    step_m = max(8.0, min(150.0, 8.5 * interval))
    d_theta = step_m / LOOP_RADIUS_M
    theta = 0.0
    seq = 1

    try:
        print(
            f"[SCENARIO 1/5] Xe {vehicle_id} di chuyển liên tục theo cung đường cong (interval={interval}s)...",
            flush=True,
        )
        last_lat, last_lng = point_on_loop(theta)
        for idx in range(6):
            lat, lng = point_on_loop(theta)
            last_lat, last_lng = lat, lng
            rssi, snr, _ = estimate_rf_metrics(lat, lng)
            _send_packet(
                session,
                endpoint,
                {
                    "vehicle_id": vehicle_id,
                    "seq": seq,
                    "gps_fix": 1,
                    "lat": lat,
                    "lng": lng,
                    "rssi": rssi,
                    "snr": snr,
                },
                timeout,
                f"S1 #{idx + 1}",
            )
            seq += 1
            theta += d_theta
            time.sleep(interval)

        print(
            "[SCENARIO 2/5] Xe dừng tại chỗ với nhiễu GPS < 4m (kiểm tra lọc tĩnh & STOPPED)...",
            flush=True,
        )
        for idx in range(7):
            angle = idx * 1.1
            jitter_r = random.uniform(1.0, 2.8)
            j_lat, j_lng = offset_meters(
                last_lat,
                last_lng,
                jitter_r * math.sin(angle),
                jitter_r * math.cos(angle),
            )
            rssi, snr, _ = estimate_rf_metrics(j_lat, j_lng)
            _send_packet(
                session,
                endpoint,
                {
                    "vehicle_id": vehicle_id,
                    "seq": seq,
                    "gps_fix": 1,
                    "lat": j_lat,
                    "lng": j_lng,
                    "rssi": rssi,
                    "snr": snr,
                },
                timeout,
                f"S2 #{idx + 1}",
            )
            seq += 1
            time.sleep(interval)

        print(
            "[SCENARIO 3/5] Giả lập rớt 2 gói tin liên tiếp (seq nhảy +3 -> nét đứt & PLR)...",
            flush=True,
        )
        seq += 2  # Skip 2 sequence numbers
        theta += d_theta * 1.4
        lat, lng = point_on_loop(theta)
        rssi, snr, _ = estimate_rf_metrics(lat, lng)
        _send_packet(
            session,
            endpoint,
            {
                "vehicle_id": vehicle_id,
                "seq": seq,
                "gps_fix": 1,
                "lat": lat,
                "lng": lng,
                "rssi": rssi - 8,
                "snr": round(snr - 2.0, 2),
            },
            timeout,
            "S3 DROP-2",
        )
        seq += 1
        time.sleep(interval)

        print(
            "[SCENARIO 4/5] Gửi 1 gói gps_fix = 0 (giữ nguyên tọa độ cũ, cập nhật RSSI/SNR)...",
            flush=True,
        )
        _send_packet(
            session,
            endpoint,
            {
                "vehicle_id": vehicle_id,
                "seq": seq,
                "gps_fix": 0,
                "lat": 0.0,
                "lng": 0.0,
                "rssi": -108,
                "snr": -2.5,
            },
            timeout,
            "S4 NO-FIX",
        )

        print("[SCENARIO 5/5] Ngừng gửi gói để kiểm tra chuyển trạng thái OFFLINE.", flush=True)
        if wait_offline:
            cfg = session.get(f"{base}/api/gateway-location", timeout=timeout).json()
            timeout_s = int(cfg.get("offline_timeout_s", 45))
            deadline = time.time() + timeout_s + 10
            print(f"[SCENARIO 5/5] Đang chờ tối đa {timeout_s + 10}s cho OFFLINE...", flush=True)
            while time.time() < deadline:
                vehicles = session.get(f"{base}/api/vehicles", timeout=timeout).json().get("vehicles", [])
                match = next((item for item in vehicles if item["vehicle_id"] == vehicle_id), None)
                if match and match["status"] == "OFFLINE":
                    print(f"[S5 OFFLINE OK] Xe {vehicle_id} đã chuyển sang OFFLINE.", flush=True)
                    break
                time.sleep(2.0)
            else:
                print("[CẢNH BÁO] Hết thời gian chờ nhưng xe chưa chuyển OFFLINE.", flush=True)
    except KeyboardInterrupt:
        print("\n[MOCK] Đã dừng kịch bản mô phỏng.", flush=True)
    finally:
        session.close()


def run_loop_sender(
    base_url: str,
    api_key: str,
    vehicle_id: int,
    count: int,
    interval: float,
    drop_prob: float,
    timeout: float,
) -> None:
    """Send simulated moving vehicle packets continuously with periodic seq gaps."""
    endpoint = f"{base_url.rstrip('/')}/api/telemetry"
    session = requests.Session()
    session.headers.update({"X-API-Key": api_key, "Content-Type": "application/json"})

    step_m = max(7.5, min(150.0, 8.5 * interval))
    d_theta = step_m / LOOP_RADIUS_M
    theta = 0.0
    seq = 1
    sent = 0
    had_drop = False

    print(f"[MOCK-LOOP] Gửi dữ liệu xe {vehicle_id} tới {endpoint} (count={count or 'vô hạn'})", flush=True)

    try:
        while count <= 0 or sent < count:
            if sent > 0:
                should_drop = (
                    (drop_prob > 0 and not had_drop and sent == 3)
                    or (random.random() < drop_prob)
                )
                if should_drop:
                    seq += 1
                    had_drop = True

            lat, lng = point_on_loop(theta)
            rssi, snr, _ = estimate_rf_metrics(lat, lng)
            _send_packet(
                session,
                endpoint,
                {
                    "vehicle_id": vehicle_id,
                    "seq": seq,
                    "gps_fix": 1,
                    "lat": lat,
                    "lng": lng,
                    "rssi": rssi,
                    "snr": snr,
                },
                timeout,
                f"OK #{sent + 1}",
            )

            sent += 1
            seq += 1
            theta += d_theta
            if count <= 0 or sent < count:
                time.sleep(interval)
    except KeyboardInterrupt:
        print("\n[MOCK-LOOP] Đã dừng trình giả lập.", flush=True)
    finally:
        session.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Giả lập xe LoRa di chuyển gửi telemetry qua HTTP(S)"
    )
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8000",
        help="URL máy chủ đích (local hoặc Render)",
    )
    parser.add_argument(
        "--api-key",
        default=os.getenv("API_KEY") or "lora-secret-key-2026",
        help="Khóa X-API-Key",
    )
    parser.add_argument("--vehicle-id", type=int, default=31104, help="Mã xe giả lập")
    parser.add_argument(
        "--mode",
        choices=["scenarios", "loop"],
        default="scenarios",
        help="Chế độ chạy: scenarios (5 kịch bản thực tế) hoặc loop (chạy vòng tròn)",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=0,
        help="Số gói tin cần gửi trong chế độ loop (0 = chạy liên tục)",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=2.0,
        help="Chu kỳ gửi mỗi gói tính bằng giây (vd: 2 để test nhanh, 15 giống mạch thật)",
    )
    parser.add_argument(
        "--drop-prob",
        type=float,
        default=0.15,
        help="Xác suất bỏ qua 1 số seq trong chế độ loop (0.0 - 0.9)",
    )
    parser.add_argument(
        "--wait-offline",
        action="store_true",
        help="Trong chế độ scenarios, chờ tới khi xe chuyển OFFLINE ở kịch bản 5",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=20.0,
        help="Timeout HTTP tính bằng giây",
    )
    args = parser.parse_args()

    safe_interval = max(0.5, args.interval)
    if args.mode == "scenarios":
        run_scenarios(
            base_url=args.url,
            api_key=args.api_key,
            vehicle_id=args.vehicle_id,
            interval=safe_interval,
            timeout=args.timeout,
            wait_offline=args.wait_offline,
        )
    else:
        run_loop_sender(
            base_url=args.url,
            api_key=args.api_key,
            vehicle_id=args.vehicle_id,
            count=args.count,
            interval=safe_interval,
            drop_prob=max(0.0, min(0.9, args.drop_prob)),
            timeout=args.timeout,
        )


if __name__ == "__main__":
    main()
