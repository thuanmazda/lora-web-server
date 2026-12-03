"""USB-C Serial COM bridge forwarding ESP32 LoRa Gateway CSV logs to local/cloud HTTP(S) API."""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Any

import requests
import serial
from serial.tools import list_ports

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass

USB_UART_KEYWORDS = (
    "cp210",
    "ch340",
    "ch9102",
    "ftdi",
    "silicon labs",
    "usb serial",
    "uart",
)


def _is_usb_uart_port(port_info: Any) -> bool:
    """Return True if serial port metadata matches common USB-to-UART adapters."""
    text = " ".join(
        str(part or "")
        for part in (port_info.description, port_info.manufacturer, port_info.hwid)
    ).lower()
    return any(keyword in text for keyword in USB_UART_KEYWORDS)


def _is_permission_denied(exc: BaseException) -> bool:
    """Detect Windows Access is denied / PermissionError on serial port open."""
    cause = getattr(exc, "__cause__", None)
    msg = str(exc)
    return (
        isinstance(exc, PermissionError)
        or isinstance(cause, PermissionError)
        or "PermissionError" in msg
        or "Access is denied" in msg
    )


def parse_gw_csv_line(line: str) -> dict[str, Any] | None:
    """Extract and parse a [GW_CSV] record from a noisy serial line, or return None.

    Expected format:
        [GW_CSV],uptime_ms,vehicleId,seq,gpsFix,lat,lng,rssi,snr,plr
    Example:
        [GW_CSV],272076,31104,36,1,10.803736,106.703537,-103,8.75,5.26
    """
    idx = line.find("[GW_CSV],")
    if idx == -1:
        return None

    cleaned = line[idx:].strip()
    parts = [p.strip() for p in cleaned.split(",")]
    if len(parts) < 9 or parts[0] != "[GW_CSV]":
        return None

    try:
        vehicle_id = int(parts[2])
        seq = int(parts[3])
        gps_fix = int(parts[4])
        lat = float(parts[5])
        lng = float(parts[6])
        rssi = int(round(float(parts[7])))
        snr = float(parts[8])
    except (ValueError, IndexError):
        return None

    return {
        "vehicle_id": vehicle_id,
        "seq": seq,
        "gps_fix": gps_fix,
        "lat": lat,
        "lng": lng,
        "rssi": rssi,
        "snr": snr,
    }


def choose_com_port() -> str:
    """List available serial ports (prioritizing USB-to-UART drivers) for selection."""
    ports = sorted(
        list(list_ports.comports()),
        key=lambda p: (0 if _is_usb_uart_port(p) else 1, p.device),
    )
    if not ports:
        print("[LỖI] Không tìm thấy cổng COM/Serial nào đang kết nối.", file=sys.stderr, flush=True)
        sys.exit(1)

    print("Danh sách cổng Serial hiện có:", flush=True)
    for idx, port in enumerate(ports, start=1):
        desc = port.description or "Thiết bị Serial"
        tag = "[USB-UART] " if _is_usb_uart_port(port) else ""
        print(f"  {idx}. {port.device} - {tag}{desc}", flush=True)

    while True:
        choice = input(f"Chọn số thứ tự cổng (1-{len(ports)}) hoặc nhập tên cổng: ").strip()
        if not choice:
            continue
        if choice.isdigit():
            pos = int(choice)
            if 1 <= pos <= len(ports):
                return ports[pos - 1].device
        else:
            return choice
        print("Lựa chọn không hợp lệ, vui lòng thử lại.", flush=True)


def run_bridge(
    port: str,
    baud: int,
    base_url: str,
    api_key: str,
    timeout: float,
    verbose: bool = False,
) -> None:
    """Read serial lines continuously and POST valid [GW_CSV] telemetry to the server."""
    endpoint = f"{base_url.rstrip('/')}/api/telemetry"
    session = requests.Session()
    session.headers.update(
        {
            "X-API-Key": api_key,
            "Content-Type": "application/json",
        }
    )

    print(
        f"[BRIDGE] Đang kết nối {port} @ {baud} baud -> {endpoint} (timeout={timeout}s)",
        flush=True,
    )

    try:
        while True:
            ser: serial.Serial | None = None
            try:
                ser = serial.Serial()
                ser.port = port
                ser.baudrate = baud
                ser.timeout = 1.0
                # Disable DTR/RTS to avoid resetting the ESP32 when opening the port.
                ser.dtr = False
                ser.rts = False
                ser.open()

                print(f"[SERIAL] Đã mở cổng {port}. Đang chờ dữ liệu [GW_CSV]...", flush=True)

                while True:
                    raw_bytes = ser.readline()
                    if not raw_bytes:
                        continue

                    line = raw_bytes.decode("utf-8", errors="ignore").strip()
                    if not line:
                        continue

                    payload = parse_gw_csv_line(line)
                    if payload is None:
                        if verbose:
                            print(f"[SERIAL-INFO] {line}", flush=True)
                        continue

                    csv_slice = line[line.find("[GW_CSV],") :]
                    gps_status = (
                        f"GPS OK ({payload['lat']:.6f}, {payload['lng']:.6f})"
                        if payload["gps_fix"] > 0
                        else "GPS chưa fix (trong nhà - sóng LoRa vẫn thông)"
                    )
                    print(f"[RX] {csv_slice} -> {gps_status}", flush=True)

                    try:
                        resp = session.post(endpoint, json=payload, timeout=timeout)
                        if 200 <= resp.status_code < 300:
                            try:
                                data = resp.json()
                            except ValueError:
                                data = {}
                            if not isinstance(data, dict):
                                data = {}
                            v = data.get("vehicle") or {}
                            log_item = data.get("log") or {}
                            if v or log_item:
                                print(
                                    f"[HTTP {resp.status_code}] Xe {payload['vehicle_id']} | "
                                    f"seq={payload['seq']} | mất={log_item.get('lost_packets_before', 0)} | "
                                    f"status={v.get('status', '--')} | "
                                    f"speed={v.get('last_speed_kmh', 0)} km/h | "
                                    f"rssi={payload['rssi']} dBm | snr={payload['snr']} dB",
                                    flush=True,
                                )
                            else:
                                print(
                                    f"[HTTP {resp.status_code}] OK | id={data.get('id', '--')} | "
                                    f"Xe {payload['vehicle_id']} | seq={payload['seq']} | "
                                    f"fix={payload['gps_fix']} | rssi={payload['rssi']} dBm | "
                                    f"snr={payload['snr']} dB",
                                    flush=True,
                                )
                        else:
                            print(
                                f"[CẢNH BÁO] Server trả về HTTP {resp.status_code}: {resp.text[:200]}",
                                flush=True,
                            )
                    except requests.RequestException as exc:
                        print(
                            f"[CẢNH BÁO] Gửi thất bại tạm thời (server có thể đang khởi động lại): {exc}",
                            flush=True,
                        )
            except (PermissionError, serial.SerialException) as exc:
                if _is_permission_denied(exc):
                    print(
                        f"[LỖI] Không thể mở cổng {port}: Access is denied / PermissionError "
                        "(cổng đang bị ứng dụng khác chiếm dụng, ví dụ PlatformIO Monitor / Arduino Serial Monitor).",
                        file=sys.stderr,
                        flush=True,
                    )
                    sys.exit(1)
                print(
                    f"[CẢNH BÁO] Mất kết nối cổng {port}: {exc}. Thử lại sau 3 giây...",
                    flush=True,
                )
                time.sleep(3.0)
            except KeyboardInterrupt:
                print("\n[BRIDGE] Đã dừng theo yêu cầu người dùng.", flush=True)
                break
            finally:
                if ser is not None and ser.is_open:
                    ser.close()
    finally:
        session.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Cầu nối Serial COM -> HTTP(S) POST cho hệ thống theo dõi LoRa"
    )
    parser.add_argument("--port", default=None, help="Tên cổng COM (vd: COM5, /dev/ttyUSB0)")
    parser.add_argument("--baud", type=int, default=115200, help="Tốc độ baud (mặc định 115200)")
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8000",
        help="URL máy chủ đích (vd: https://your-app.onrender.com)",
    )
    parser.add_argument(
        "--api-key",
        default=os.getenv("API_KEY") or "lora-secret-key-2026",
        help="Khóa X-API-Key xác thực với server",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=20.0,
        help="Timeout HTTP tính bằng giây (mặc định 20s)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="In thêm các dòng log văn bản bình thường không phải [GW_CSV]",
    )
    args = parser.parse_args()

    selected_port = args.port or choose_com_port()
    run_bridge(
        port=selected_port,
        baud=args.baud,
        base_url=args.url,
        api_key=args.api_key,
        timeout=args.timeout,
        verbose=args.verbose,
    )


if __name__ == "__main__":
    main()
