# Hệ thống Theo dõi Phương tiện & Phân tích Tín hiệu LoRa (Cloud-Ready)

Web server trực tuyến phục vụ đồ án theo dõi phương tiện sử dụng **ESP32 + GPS NEO-6M + LoRa SX1278 (433 MHz)**.
Hệ thống hỗ trợ vừa chạy thử nhanh trên máy cá nhân (SQLite), vừa triển khai trực tuyến trên **Render.com + PostgreSQL (Neon / Supabase)** để Gateway PC (`serial_bridge.py`) hoặc ESP32 Wi-Fi đẩy dữ liệu qua HTTPS.

## 1. Định dạng log từ Gateway ESP32
Gateway ESP32 kết nối USB-C (`115200` baud) xuất chuỗi CSV chuẩn:
```text
[GW_CSV],uptime_ms,vehicleId,seq,gpsFix,lat,lng,rssi,snr,plr
```
Ví dụ:
```text
[GW_CSV],272076,31104,36,1,10.803736,106.703537,-103,8.75,5.26
```

## 2. Cấu trúc thư mục
```text
lora_web_tracker/
├── requirements.txt      # Thư viện Python cho Backend & Bridge
├── render.yaml           # Cấu hình deploy 1-click lên Render.com
├── Procfile              # Lệnh chạy Uvicorn theo biến $PORT
├── .env.example          # Mẫu biến môi trường
├── backend/              # FastAPI, SQLAlchemy (PostgreSQL/SQLite), WebSocket, xử lý GPS/RF
├── bridge/               # Cầu nối Serial COM & trình giả lập gửi telemetry HTTPS
└── frontend/             # Giao diện bản đồ Leaflet (/) & phân tích RF Chart.js (/admin)
```

## 3. Chạy & kiểm thử nhanh trên máy cá nhân (Local)

Mở terminal tại thư mục `lora_web_tracker`:

```bash
# 1. Cài đặt thư viện
pip install -r requirements.txt

# 2. (Tùy chọn) Tạo file .env từ mẫu nếu muốn đổi mật khẩu/API key
# copy .env.example .env

# 3. Khởi động máy chủ FastAPI (tự tạo file SQLite lora_tracker.db)
uvicorn backend.main:app --host 0.0.0.0 --port 8000 --reload
```

Mở trình duyệt:
- Trang theo dõi trực tuyến: `http://127.0.0.1:8000/`
- Trang quản trị & phân tích tín hiệu RF: `http://127.0.0.1:8000/admin` (mật khẩu mặc định: `admin123`)
- Kiểm tra sức khỏe server: `http://127.0.0.1:8000/health`

Mở terminal thứ hai tại `lora_web_tracker` để đẩy dữ liệu thử nghiệm:

```bash
# Giả lập xe 31104 di chuyển quanh TP.HCM và test mất gói PLR
python bridge/mock_sender.py --url http://127.0.0.1:8000 --api-key lora-secret-key-2026 --count 10 --interval 1.2

# Hoặc đọc trực tiếp từ Gateway ESP32 qua cổng USB-C (tự liệt kê COM nếu bỏ --port)
python bridge/serial_bridge.py --port COM3 --baud 115200 --url http://127.0.0.1:8000 --api-key lora-secret-key-2026
```

## 4. Triển khai trực tuyến (Render.com + Neon PostgreSQL)

### Bước 1: Tạo cơ sở dữ liệu PostgreSQL miễn phí trên Neon
1. Truy cập [https://neon.tech](https://neon.tech), đăng nhập và tạo Project mới.
2. Trong mục **Connection Details**, sao chép chuỗi kết nối PostgreSQL dạng:
   `postgresql://user:password@ep-xxxx.region.aws.neon.tech/neondb?sslmode=require`

### Bước 2: Đẩy mã nguồn lên GitHub
Đưa thư mục `lora_web_tracker` (hoặc repo chứa nó ở thư mục gốc) lên GitHub.
*(Lưu ý: Nếu repo chứa `lora_web_tracker` là thư mục con, đặt **Root Directory** trên Render là `lora_web_tracker`.)*

### Bước 3: Deploy lên Render.com
- **Cách 1 (1-click Blueprint với `render.yaml`):**
  1. Vào [Render Dashboard](https://dashboard.render.com) -> **New +** -> **Blueprint**.
  2. Chọn repository GitHub chứa `render.yaml`.
  3. Nhập các biến môi trường:
     - `DATABASE_URL`: dán chuỗi kết nối Neon ở Bước 1.
     - `ADMIN_PASSWORD`: đặt mật khẩu quản trị mạnh cho trang `/admin`.
     - `API_KEY`: Render tự sinh giá trị ngẫu nhiên (hoặc tự đặt).
- **Cách 2 (Web Service thủ công):**
  - **Runtime:** Python 3 (`PYTHON_VERSION=3.11.11`)
  - **Build Command:** `pip install -r requirements.txt`
  - **Start Command:** `uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000}`
  - **Health Check Path:** `/health`
  - Thêm các biến môi trường `DATABASE_URL`, `API_KEY`, `ADMIN_PASSWORD`.

### Bước 4: (Khuyến nghị) Giữ server Render gói Free không ngủ đông
Tạo tài khoản miễn phí trên [UptimeRobot](https://uptimerobot.com), thêm monitor HTTP(s) ping mỗi 5 phút tới:
`https://<ten-app>.onrender.com/health`

### Bước 5: Đẩy dữ liệu thật từ Gateway lên Cloud
```bash
python bridge/serial_bridge.py --port COM3 --baud 115200 --url https://<ten-app>.onrender.com --api-key <API_KEY_TREN_RENDER>
```

## 5. Danh sách API chính
| Phương thức | Đường dẫn | Xác thực | Mô tả |
|---|---|---|---|
| `GET` | `/health` | Công khai | Kiểm tra trạng thái server & kết nối DB |
| `POST` | `/api/telemetry` | `X-API-Key` | Nhận gói tin từ Serial Bridge / ESP32 |
| `GET` | `/api/vehicles` | Công khai | Danh sách xe, trạng thái, quãng đường hôm nay |
| `GET` | `/api/history?vehicle_id=...&date=YYYY-MM-DD` | Công khai | Lộ trình theo ngày (UTC+7) |
| `GET` | `/api/gateway-location` | Công khai | Tọa độ Gateway & cấu hình phiên đo |
| `WS` | `/ws` | Công khai | Luồng cập nhật vị trí & trạng thái thời gian thực |
| `POST` | `/api/admin/login` | `X-Admin-Password` | Xác thực mật khẩu quản trị |
| `GET` | `/api/admin/summary?session_tag=...` | `X-Admin-Password` | Thống kê PLR, RSSI, SNR theo từng Node |
| `GET` | `/api/admin/logs` | `X-Admin-Password` | Log gói tin thô gần nhất |
| `GET` / `PUT` | `/api/admin/config` | `X-Admin-Password` | Xem/cập nhật tọa độ Gateway & thông số LoRa |
| `GET` | `/api/admin/export.csv?session_tag=...` | `X-Admin-Password` | Xuất file CSV log tín hiệu phục vụ báo cáo |
