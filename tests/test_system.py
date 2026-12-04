"""Comprehensive automated integration & scenario tests for lora_web_tracker."""

from __future__ import annotations

import csv
import io
import json
import math
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import requests
from websockets.sync.client import connect

BASE_URL = os.getenv("TEST_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
WS_URL = BASE_URL.replace("https://", "wss://").replace("http://", "ws://") + "/ws"
API_KEY = os.getenv("API_KEY", "lora-secret-key-2026")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin123")

TEST_VEHICLE_ID = 99901
DB_PATH = Path(__file__).resolve().parent.parent / "lora_tracker.db"

API_HEADERS = {"X-API-Key": API_KEY}
ADMIN_HEADERS = {"X-Admin-Password": ADMIN_PASSWORD}


def _offset_meters(lat: float, lng: float, north_m: float, east_m: float) -> tuple[float, float]:
    meters_per_deg_lat = 111_132.0
    meters_per_deg_lng = 111_320.0 * math.cos(math.radians(lat))
    return (
        round(lat + north_m / meters_per_deg_lat, 6),
        round(lng + east_m / meters_per_deg_lng, 6),
    )


def cleanup_test_vehicle() -> None:
    """Remove only synthetic TEST_VEHICLE_ID records, leaving real hardware data untouched."""
    if not DB_PATH.exists():
        return
    con = sqlite3.connect(str(DB_PATH))
    try:
        con.execute("DELETE FROM telemetry_logs WHERE vehicle_id = ?", (TEST_VEHICLE_ID,))
        con.execute("DELETE FROM vehicles WHERE vehicle_id = ?", (TEST_VEHICLE_ID,))
        con.commit()
    finally:
        con.close()


def _find_test_vehicle() -> dict[str, Any]:
    resp = requests.get(f"{BASE_URL}/api/vehicles", timeout=5)
    assert resp.status_code == 200, resp.text
    vehicles = resp.json().get("vehicles", [])
    match = next((v for v in vehicles if v["vehicle_id"] == TEST_VEHICLE_ID), None)
    assert match is not None, f"Vehicle {TEST_VEHICLE_ID} not found in /api/vehicles"
    return match


def _get_test_logs(limit: int = 100) -> list[dict[str, Any]]:
    resp = requests.get(
        f"{BASE_URL}/api/admin/logs",
        params={"vehicle_id": TEST_VEHICLE_ID, "limit": limit},
        headers=ADMIN_HEADERS,
        timeout=5,
    )
    assert resp.status_code == 200, resp.text
    return resp.json().get("logs", [])


def _assert_compact_telemetry_response(resp: requests.Response) -> int:
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body.keys()) == {"ok", "id"}, f"Expected compact {{ok, id}}, got {body}"
    assert body["ok"] is True, body
    assert isinstance(body["id"], int) and body["id"] > 0, body
    return body["id"]


def run_all_tests() -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    cleanup_test_vehicle()

    def record(name: str, fn) -> Any:
        try:
            detail = fn()
            results.append((name, True, str(detail or "OK")))
            return detail
        except Exception as exc:
            results.append((name, False, f"{type(exc).__name__}: {exc}"))
            return None

    # 1. Health & Static Assets
    def test_health_and_pages() -> str:
        rh = requests.get(f"{BASE_URL}/health", timeout=5)
        assert rh.status_code == 200, rh.text
        hbody = rh.json()
        assert hbody.get("status") == "ok" and hbody.get("db") in ("sqlite", "postgresql"), hbody
        for path in ("/", "/admin", "/static/app.js", "/static/admin.js", "/api/gateway-location"):
            rp = requests.get(f"{BASE_URL}{path}", timeout=5)
            assert rp.status_code == 200, f"{path} -> {rp.status_code}"
        return f"200 OK (/health db={hbody['db']}, /, /admin, JS)"

    # 2. Device Ping (200/401) & Auth checks (401)
    def test_device_ping_and_auth() -> str:
        r_ping_no_key = requests.get(f"{BASE_URL}/api/device/ping", timeout=5)
        r_ping_bad_key = requests.get(
            f"{BASE_URL}/api/device/ping",
            headers={"X-API-Key": "wrong-key"},
            timeout=5,
        )
        r_ping_ok = requests.get(
            f"{BASE_URL}/api/device/ping",
            headers=API_HEADERS,
            timeout=5,
        )
        assert r_ping_no_key.status_code == 401, r_ping_no_key.status_code
        assert r_ping_bad_key.status_code == 401, r_ping_bad_key.status_code
        assert r_ping_ok.status_code == 200, r_ping_ok.text
        ping_body = r_ping_ok.json()
        assert ping_body.get("ok") is True, ping_body
        assert ping_body.get("service") == "lora-web-tracker", ping_body
        assert bool(ping_body.get("server_time_utc")), ping_body

        sample = {
            "vehicle_id": TEST_VEHICLE_ID,
            "seq": 1,
            "gps_fix": 1,
            "lat": 10.804,
            "lng": 106.704,
            "rssi": -80,
            "snr": 8.0,
        }
        r_no_key = requests.post(f"{BASE_URL}/api/telemetry", json=sample, timeout=5)
        r_bad_key = requests.post(
            f"{BASE_URL}/api/telemetry",
            json=sample,
            headers={"X-API-Key": "wrong-key"},
            timeout=5,
        )
        assert r_no_key.status_code == 401, r_no_key.status_code
        assert r_bad_key.status_code == 401, r_bad_key.status_code

        r_batch_no_key = requests.post(
            f"{BASE_URL}/api/telemetry/batch",
            json={"packets": [sample]},
            timeout=5,
        )
        r_batch_bad_key = requests.post(
            f"{BASE_URL}/api/telemetry/batch",
            json={"packets": [sample]},
            headers={"X-API-Key": "wrong-key"},
            timeout=5,
        )
        assert r_batch_no_key.status_code == 401, r_batch_no_key.status_code
        assert r_batch_bad_key.status_code == 401, r_batch_bad_key.status_code

        for method, path in (
            ("POST", "/api/admin/login"),
            ("GET", "/api/admin/summary"),
            ("GET", "/api/admin/logs"),
            ("GET", "/api/admin/config"),
            ("GET", "/api/admin/export.csv"),
        ):
            r_bad = requests.request(
                method,
                f"{BASE_URL}{path}",
                headers={"X-Admin-Password": "wrong-password"},
                timeout=5,
            )
            assert r_bad.status_code == 401, f"{method} {path} -> {r_bad.status_code}"
        return "GET /api/device/ping 200/401 + 401 trên mọi route bảo vệ"

    # 3. Single Telemetry with freq_err=-4280 & Compact Response
    def test_single_telemetry_freq_err() -> str:
        resp = requests.post(
            f"{BASE_URL}/api/telemetry",
            json={
                "vehicle_id": TEST_VEHICLE_ID,
                "seq": 1,
                "gps_fix": 1,
                "lat": 10.804000,
                "lng": 106.704000,
                "rssi": -82,
                "snr": 8.75,
                "freq_err": -4280,
            },
            headers=API_HEADERS,
            timeout=5,
        )
        log_id = _assert_compact_telemetry_response(resp)

        logs = _get_test_logs(limit=10)
        matched = next((item for item in logs if item["id"] == log_id), None)
        assert matched is not None, f"Log id={log_id} not found in /api/admin/logs"
        assert matched["freq_err"] == -4280.0, matched
        return f"compact {{ok:True, id:{log_id}}} | freq_err={matched['freq_err']} Hz"

    # 4. Batch Telemetry (3 sequential packets + WS broadcast + max_length=50 check)
    def test_batch_telemetry() -> str:
        batch_packets = [
            {
                "vehicle_id": TEST_VEHICLE_ID,
                "seq": 2,
                "gps_fix": 1,
                "lat": 10.804100,
                "lng": 106.704050,
                "rssi": -84,
                "snr": 8.25,
                "freq_err": -1100,
            },
            {
                "vehicle_id": TEST_VEHICLE_ID,
                "seq": 3,
                "gps_fix": 1,
                "lat": 10.804200,
                "lng": 106.704120,
                "rssi": -86,
                "snr": 7.75,
                "freq_err": -1250.5,
            },
            {
                "vehicle_id": TEST_VEHICLE_ID,
                "seq": 4,
                "gps_fix": 1,
                "lat": 10.804300,
                "lng": 106.704200,
                "rssi": -88,
                "snr": 7.25,
                "freq_err": -1400,
            },
        ]

        got_batch_ws = False
        with connect(WS_URL) as ws:
            resp = requests.post(
                f"{BASE_URL}/api/telemetry/batch",
                json={"packets": batch_packets},
                headers=API_HEADERS,
                timeout=5,
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body.get("ok") is True, body
            assert body.get("count") == 3, body
            ids = body.get("ids")
            assert isinstance(ids, list) and len(ids) == 3 and all(isinstance(i, int) for i in ids), body

            raw = ws.recv(timeout=5)
            msg = json.loads(raw)
            if (
                msg.get("type") == "telemetry"
                and msg.get("vehicle", {}).get("vehicle_id") == TEST_VEHICLE_ID
                and msg.get("log", {}).get("seq") == 4
            ):
                got_batch_ws = True

        assert got_batch_ws, "Did not receive expected /ws telemetry broadcast after batch upload"

        logs_by_id = {item["id"]: item for item in _get_test_logs(limit=20)}
        for pkt, log_id in zip(batch_packets, ids):
            assert log_id in logs_by_id, f"Batch log id={log_id} not persisted"
            assert logs_by_id[log_id]["seq"] == pkt["seq"], logs_by_id[log_id]
            assert logs_by_id[log_id]["freq_err"] == float(pkt["freq_err"]), logs_by_id[log_id]

        # Enforce max_length=50 validation
        oversized = requests.post(
            f"{BASE_URL}/api/telemetry/batch",
            json={"packets": [batch_packets[0]] * 51},
            headers=API_HEADERS,
            timeout=5,
        )
        assert oversized.status_code == 422, oversized.status_code

        # Reset synthetic vehicle 99901 before running the 5 sequential scenarios
        cleanup_test_vehicle()
        return f"count=3 | ids={ids} | WS broadcast seq=4 OK | 51->422"

    seq = 1
    base_lat, base_lng = 10.804000, 106.704000
    last_valid_coords: dict[str, float] = {}
    dist_after_s1 = 0.0

    # 5. Scenario 1: Continuous curved movement
    def test_scenario_1_moving() -> str:
        nonlocal seq, base_lat, base_lng, dist_after_s1
        # Curved trajectory: turning north-east (~12 m per step, 0.8s interval -> ~54 km/h)
        steps = [(0.0, 0.0), (11.0, 4.0), (10.0, 7.0), (8.0, 10.0), (5.0, 12.0)]
        for idx, (dn, de) in enumerate(steps):
            if idx > 0:
                time.sleep(0.8)
            base_lat, base_lng = _offset_meters(base_lat, base_lng, dn, de)
            payload: dict[str, Any] = {
                "vehicle_id": TEST_VEHICLE_ID,
                "seq": seq,
                "gps_fix": 1,
                "lat": base_lat,
                "lng": base_lng,
                "rssi": -78 - idx,
                "snr": 9.5 - idx * 0.2,
            }
            if idx == len(steps) - 1:
                payload["freq_err"] = -4280
            resp = requests.post(
                f"{BASE_URL}/api/telemetry",
                json=payload,
                headers=API_HEADERS,
                timeout=5,
            )
            _assert_compact_telemetry_response(resp)
            seq += 1

        v = _find_test_vehicle()
        assert v["status"] == "MOVING", v
        assert v["last_speed_kmh"] > 3.0, v
        assert v["today_distance_km"] > 0.03, v
        assert v["today_avg_speed_kmh"] > 3.0, v
        assert v["today_packet_count"] == 5, v
        dist_after_s1 = v["today_distance_km"]
        return f"MOVING | speed={v['last_speed_kmh']} km/h | dist={dist_after_s1} km"

    # 6. Scenario 2: Stationary jitter < 4m
    def test_scenario_2_static_filter() -> str:
        nonlocal seq
        jitter_offsets = [
            (1.2, 0.8), (-1.4, 0.9), (0.9, -1.6), (-0.8, -1.1), (1.5, 0.5),
            (-1.2, 1.3), (0.6, -1.2), (-0.9, 0.7), (1.1, -0.9), (0.4, 0.8),
        ]
        jitter_ids: list[int] = []
        for dn, de in jitter_offsets:
            time.sleep(0.3)
            j_lat, j_lng = _offset_meters(base_lat, base_lng, dn, de)
            resp = requests.post(
                f"{BASE_URL}/api/telemetry",
                json={
                    "vehicle_id": TEST_VEHICLE_ID,
                    "seq": seq,
                    "gps_fix": 1,
                    "lat": j_lat,
                    "lng": j_lng,
                    "rssi": -83,
                    "snr": 8.0,
                },
                headers=API_HEADERS,
                timeout=5,
            )
            jitter_ids.append(_assert_compact_telemetry_response(resp))
            seq += 1

        logs_by_id = {item["id"]: item for item in _get_test_logs(limit=30)}
        for log_id in jitter_ids:
            assert logs_by_id[log_id]["step_distance_m"] == 0.0, logs_by_id[log_id]

        v = _find_test_vehicle()
        assert v["status"] == "STOPPED", v
        assert v["today_distance_km"] == dist_after_s1, (v["today_distance_km"], dist_after_s1)
        return f"STOPPED | step=0m | dist giữ nguyên={v['today_distance_km']} km"

    # 7. Scenario 3: Drop 2 consecutive packets (seq jump +3) + History/Admin PLR
    def test_scenario_3_packet_loss() -> str:
        nonlocal seq, base_lat, base_lng, last_valid_coords
        time.sleep(0.8)
        seq += 2  # Skip 2 packets
        base_lat, base_lng = _offset_meters(base_lat, base_lng, 12.0, 9.0)
        resp = requests.post(
            f"{BASE_URL}/api/telemetry",
            json={
                "vehicle_id": TEST_VEHICLE_ID,
                "seq": seq,
                "gps_fix": 1,
                "lat": base_lat,
                "lng": base_lng,
                "rssi": -96,
                "snr": 4.5,
            },
            headers=API_HEADERS,
            timeout=5,
        )
        drop_log_id = _assert_compact_telemetry_response(resp)
        logs_by_id = {item["id"]: item for item in _get_test_logs(limit=30)}
        assert logs_by_id[drop_log_id]["lost_packets_before"] == 2, logs_by_id[drop_log_id]
        last_valid_coords = {"lat": base_lat, "lng": base_lng}
        seq += 1

        rh = requests.get(
            f"{BASE_URL}/api/history", params={"vehicle_id": TEST_VEHICLE_ID}, timeout=5
        )
        assert rh.status_code == 200, rh.text
        hdata = rh.json()
        pts = hdata["points"]
        assert len(pts) == 16, len(pts)
        assert pts[-1]["lost_packets_before"] == 2, pts[-1]
        assert pts[-1]["distance_to_gw_m"] is not None, pts[-1]
        assert "freq_err" in pts[-1], pts[-1]
        assert pts[4]["freq_err"] == -4280.0, pts[4]

        rs = requests.get(f"{BASE_URL}/api/admin/summary", headers=ADMIN_HEADERS, timeout=5)
        assert rs.status_code == 200, rs.text
        node = next(n for n in rs.json()["nodes"] if n["vehicle_id"] == TEST_VEHICLE_ID)
        assert node["received_packets"] == 16 and node["lost_packets"] == 2, node
        assert node["plr_percent"] == 11.11, node
        return f"lost=2 | PLR={node['plr_percent']}% | history={len(pts)} điểm"

    # 8. Scenario 4: gps_fix = 0 preserves valid coordinates
    def test_scenario_4_gps_no_fix() -> str:
        nonlocal seq
        resp = requests.post(
            f"{BASE_URL}/api/telemetry",
            json={
                "vehicle_id": TEST_VEHICLE_ID,
                "seq": seq,
                "gps_fix": 0,
                "lat": 0.0,
                "lng": 0.0,
                "rssi": -109,
                "snr": -3.25,
            },
            headers=API_HEADERS,
            timeout=5,
        )
        _assert_compact_telemetry_response(resp)
        seq += 1

        v = _find_test_vehicle()
        assert v["last_gps_fix"] == 0, v
        assert v["last_lat"] == last_valid_coords["lat"], v
        assert v["last_lng"] == last_valid_coords["lng"], v
        assert v["last_rssi"] == -109 and v["last_snr"] == -3.25, v
        assert v["today_packet_count"] == 17, v

        rh = requests.get(
            f"{BASE_URL}/api/history", params={"vehicle_id": TEST_VEHICLE_ID}, timeout=5
        ).json()
        assert rh["point_count"] == 16 and rh["total_packets_day"] == 17, rh
        return f"Tọa độ giữ nguyên ({v['last_lat']}, {v['last_lng']}) | RSSI=-109"

    # 9. Scenario 5: Offline timeout via WebSocket
    def test_scenario_5_offline_ws() -> str:
        rc = requests.get(f"{BASE_URL}/api/admin/config", headers=ADMIN_HEADERS, timeout=5)
        assert rc.status_code == 200, rc.text
        orig_cfg = rc.json()

        try:
            short_cfg = dict(orig_cfg, offline_timeout_s=5)
            ru = requests.put(
                f"{BASE_URL}/api/admin/config",
                json=short_cfg,
                headers=ADMIN_HEADERS,
                timeout=5,
            )
            assert ru.status_code == 200 and ru.json()["offline_timeout_s"] == 5, ru.text

            got_offline_ws = False
            with connect(WS_URL) as ws:
                ws.send("ping")
                pong = json.loads(ws.recv(timeout=5))
                assert pong == {"type": "pong"}, pong

                deadline = time.time() + 15.0
                while time.time() < deadline:
                    remaining = max(0.5, deadline - time.time())
                    try:
                        raw = ws.recv(timeout=remaining)
                    except TimeoutError:
                        break
                    msg = json.loads(raw)
                    if (
                        msg.get("type") == "vehicle_status"
                        and msg.get("vehicle", {}).get("vehicle_id") == TEST_VEHICLE_ID
                        and msg.get("vehicle", {}).get("status") == "OFFLINE"
                    ):
                        got_offline_ws = True
                        break

            assert got_offline_ws, "Did not receive OFFLINE WebSocket broadcast within 15s"
            v = _find_test_vehicle()
            assert v["status"] == "OFFLINE", v
            return "WS broadcast vehicle_status=OFFLINE thành công"
        finally:
            requests.put(
                f"{BASE_URL}/api/admin/config",
                json=orig_cfg,
                headers=ADMIN_HEADERS,
                timeout=5,
            )

    # 10. Admin Session Create / Edit / Activate / Delete CRUD
    def test_admin_sessions_crud() -> str:
        nonlocal seq
        test_tag = "TEST_SESSION_99"
        edited_tag = "TEST_SESSION_99_EDITED"
        # Auth 401 checks
        for method, path in (
            ("GET", "/api/admin/sessions"),
            ("POST", "/api/admin/sessions"),
            ("PUT", f"/api/admin/sessions/{test_tag}"),
            ("DELETE", f"/api/admin/sessions/{test_tag}"),
        ):
            body = None
            if method == "POST":
                body = {"session_tag": test_tag, "sf": 9}
            elif method == "PUT":
                body = {"new_session_tag": edited_tag, "sf": 12}
            r401 = requests.request(
                method,
                f"{BASE_URL}{path}",
                headers={"X-Admin-Password": "wrong-password"},
                json=body,
                timeout=5,
            )
            assert r401.status_code == 401, f"{method} {path} -> {r401.status_code}"

        r_list = requests.get(f"{BASE_URL}/api/admin/sessions", headers=ADMIN_HEADERS, timeout=5)
        assert r_list.status_code == 200, r_list.text
        orig_active = r_list.json()["active_session_tag"]

        try:
            r_create = requests.post(
                f"{BASE_URL}/api/admin/sessions",
                json={"session_tag": test_tag, "sf": 9, "activate": True},
                headers=ADMIN_HEADERS,
                timeout=5,
            )
            assert r_create.status_code == 200, r_create.text
            assert r_create.json()["active_session_tag"] == test_tag, r_create.json()

            r_sum = requests.get(f"{BASE_URL}/api/admin/summary", headers=ADMIN_HEADERS, timeout=5)
            assert test_tag in r_sum.json()["available_sessions"], r_sum.json()

            r_pkt = requests.post(
                f"{BASE_URL}/api/telemetry",
                json={
                    "vehicle_id": TEST_VEHICLE_ID,
                    "seq": seq,
                    "gps_fix": 0,
                    "lat": 0.0,
                    "lng": 0.0,
                    "rssi": -91,
                    "snr": 6.5,
                },
                headers=API_HEADERS,
                timeout=5,
            )
            _assert_compact_telemetry_response(r_pkt)
            seq += 1

            newest_log = _get_test_logs(limit=1)[0]
            assert newest_log["session_tag"] == test_tag, newest_log

            # Duplicate rename conflict -> 409
            r_dup = requests.put(
                f"{BASE_URL}/api/admin/sessions/{test_tag}",
                json={"new_session_tag": orig_active, "sf": 10},
                headers=ADMIN_HEADERS,
                timeout=5,
            )
            assert r_dup.status_code == 409, r_dup.status_code

            # Rename TEST_SESSION_99 -> TEST_SESSION_99_EDITED (sf=12)
            r_edit = requests.put(
                f"{BASE_URL}/api/admin/sessions/{test_tag}",
                json={"new_session_tag": edited_tag, "sf": 12},
                headers=ADMIN_HEADERS,
                timeout=5,
            )
            assert r_edit.status_code == 200, r_edit.text
            edit_data = r_edit.json()
            assert edit_data["updated_logs"] == 1, edit_data
            assert edit_data["active_session_tag"] == edited_tag, edit_data
            assert edit_data["sf"] == 12, edit_data

            newest_edited_log = _get_test_logs(limit=1)[0]
            assert newest_edited_log["session_tag"] == edited_tag, newest_edited_log

            r_act = requests.put(
                f"{BASE_URL}/api/admin/sessions/{orig_active}/activate",
                headers=ADMIN_HEADERS,
                timeout=5,
            )
            assert r_act.status_code == 200 and r_act.json()["active_session_tag"] == orig_active

            r_del = requests.delete(
                f"{BASE_URL}/api/admin/sessions/{edited_tag}",
                headers=ADMIN_HEADERS,
                timeout=5,
            )
            assert r_del.status_code == 200, r_del.text
            del_data = r_del.json()
            assert del_data["deleted_logs"] == 1 and del_data["active_session_tag"] == orig_active, del_data

            r_after = requests.get(f"{BASE_URL}/api/admin/sessions", headers=ADMIN_HEADERS, timeout=5)
            tags_after = [s["session_tag"] for s in r_after.json()["sessions"]]
            assert test_tag not in tags_after and edited_tag not in tags_after, tags_after
            return f"Tạo/Sửa/Kích hoạt/Xoá '{edited_tag}' OK | đã khôi phục '{orig_active}'"
        finally:
            requests.put(
                f"{BASE_URL}/api/admin/sessions/{orig_active}/activate",
                headers=ADMIN_HEADERS,
                timeout=5,
            )
            requests.delete(
                f"{BASE_URL}/api/admin/sessions/{test_tag}",
                headers=ADMIN_HEADERS,
                timeout=5,
            )
            requests.delete(
                f"{BASE_URL}/api/admin/sessions/{edited_tag}",
                headers=ADMIN_HEADERS,
                timeout=5,
            )

    # 11. Admin Login + CSV Export
    def test_admin_csv_export() -> str:
        rl = requests.post(f"{BASE_URL}/api/admin/login", headers=ADMIN_HEADERS, timeout=5)
        assert rl.status_code == 200 and rl.json()["authenticated"] is True, rl.text

        rcsv = requests.get(f"{BASE_URL}/api/admin/export.csv", headers=ADMIN_HEADERS, timeout=5)
        assert rcsv.status_code == 200, rcsv.status_code
        raw_bytes = rcsv.content
        assert raw_bytes.startswith(b"\xef\xbb\xbf"), "Missing UTF-8 BOM for Excel"
        decoded = raw_bytes.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(decoded))
        assert reader.fieldnames is not None and "freq_err" in reader.fieldnames, reader.fieldnames
        rows = [r for r in reader if r["vehicle_id"] == str(TEST_VEHICLE_ID)]
        assert len(rows) == 17, len(rows)
        assert float(rows[4]["freq_err"]) == -4280.0, rows[4]
        return f"UTF-8 BOM + cột freq_err hợp lệ | {len(rows)} dòng CSV xe {TEST_VEHICLE_ID}"

    try:
        record("Health & Static Routes", test_health_and_pages)
        record("Device Ping (200/401) & Auth 401", test_device_ping_and_auth)
        record("Single Telemetry (compact JSON + freq_err=-4280)", test_single_telemetry_freq_err)
        record("Batch Telemetry (3 packets + WS + max 50)", test_batch_telemetry)
        record("Kịch bản 1: Di chuyển cong & HUD", test_scenario_1_moving)
        record("Kịch bản 2: Đứng yên nhiễu <4m (STOPPED)", test_scenario_2_static_filter)
        record("Kịch bản 3: Rớt 2 gói & PLR/Nét đứt", test_scenario_3_packet_loss)
        record("Kịch bản 4: gps_fix=0 giữ tọa độ", test_scenario_4_gps_no_fix)
        record("Kịch bản 5: Timeout OFFLINE qua WS", test_scenario_5_offline_ws)
        record("Admin Sessions CRUD (Thêm/Kích hoạt/Xoá)", test_admin_sessions_crud)
        record("Admin Login & Export CSV (UTF-8 BOM)", test_admin_csv_export)
    finally:
        cleanup_test_vehicle()

    return results


def test_full_system() -> None:
    """Pytest entry point."""
    outcomes = run_all_tests()
    failures = [item for item in outcomes if not item[1]]
    assert not failures, f"Failed checks: {failures}"


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    outcomes = run_all_tests()
    print("\n=== KẾT QUẢ KIỂM THỬ HỆ THỐNG ===")
    all_passed = True
    for name, ok, detail in outcomes:
        badge = "PASS" if ok else "FAIL"
        if not ok:
            all_passed = False
        print(f"[{badge}] {name}: {detail}")
    sys.exit(0 if all_passed else 1)
