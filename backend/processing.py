"""Geodesic distance, GPS noise filtering, EMA velocity smoothing, and PLR math."""

from __future__ import annotations

import math
from dataclasses import dataclass

EARTH_RADIUS_M = 6_371_000.0
MIN_STEP_DISTANCE_M = 5.0
MAX_RAW_SPEED_KMH = 100.0
EMA_ALPHA = 0.35
MOVING_SPEED_THRESHOLD_KMH = 3.0


@dataclass(frozen=True)
class MotionResult:
    """Computed motion metrics for a valid GPS telemetry fix."""

    step_distance_m: float
    raw_speed_kmh: float
    filtered_speed_kmh: float
    distance_to_gw_m: float
    status: str


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Calculate great-circle distance in meters between two WGS-84 coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)

    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_M * c


def compute_lost_packets(seq: int, last_seq: int | None) -> int:
    """Compute lost packets between consecutive sequence numbers."""
    if last_seq is None:
        return 0
    if seq > last_seq:
        return seq - last_seq - 1
    return 0


def process_gps_motion(
    lat: float,
    lng: float,
    prev_lat: float | None,
    prev_lng: float | None,
    dt_seconds: float | None,
    prev_speed_kmh: float,
    gw_lat: float,
    gw_lng: float,
) -> MotionResult:
    """Apply static drift/jump filtering and EMA velocity smoothing on a valid GPS fix."""
    distance_to_gw = round(haversine_m(lat, lng, gw_lat, gw_lng), 2)

    step_distance_m = 0.0
    raw_speed_kmh = 0.0

    if (
        prev_lat is not None
        and prev_lng is not None
        and dt_seconds is not None
        and dt_seconds > 0.0
    ):
        dist_m = haversine_m(prev_lat, prev_lng, lat, lng)
        candidate_speed_kmh = (dist_m / dt_seconds) * 3.6
        if dist_m >= MIN_STEP_DISTANCE_M and candidate_speed_kmh <= MAX_RAW_SPEED_KMH:
            step_distance_m = dist_m
            raw_speed_kmh = candidate_speed_kmh

    filtered_speed = EMA_ALPHA * raw_speed_kmh + (1.0 - EMA_ALPHA) * prev_speed_kmh
    status = "MOVING" if filtered_speed > MOVING_SPEED_THRESHOLD_KMH else "STOPPED"

    return MotionResult(
        step_distance_m=round(step_distance_m, 2),
        raw_speed_kmh=round(raw_speed_kmh, 2),
        filtered_speed_kmh=round(filtered_speed, 2),
        distance_to_gw_m=distance_to_gw,
        status=status,
    )
