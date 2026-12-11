(() => {
  const DEFAULT_CENTER = [10.80375, 106.70355];
  const GAP_THRESHOLD_S = 25;

  const STATUS_META = {
    MOVING: {
      label: 'Đang chạy',
      color: '#16a34a',
      badgeClass: 'bg-green-100 text-green-800 border-green-200',
    },
    STOPPED: {
      label: 'Đang dừng',
      color: '#eab308',
      badgeClass: 'bg-yellow-100 text-yellow-800 border-yellow-200',
    },
    OFFLINE: {
      label: 'Mất tín hiệu',
      color: '#dc2626',
      badgeClass: 'bg-red-100 text-red-800 border-red-200',
    },
  };

  const map = L.map('map').setView(DEFAULT_CENTER, 16);

  const googleRoadLayer = L.tileLayer(
    'https://mt{s}.google.com/vt/lyrs=m&x={x}&y={y}&z={z}',
    {
      subdomains: ['0', '1', '2', '3'],
      maxZoom: 20,
      attribution: '&copy; Google Maps',
    }
  );

  const googleHybridLayer = L.tileLayer(
    'https://mt{s}.google.com/vt/lyrs=y&x={x}&y={y}&z={z}',
    {
      subdomains: ['0', '1', '2', '3'],
      maxZoom: 20,
      attribution: '&copy; Google Satellite',
    }
  );

  const esriStreetLayer = L.tileLayer(
    'https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}',
    {
      maxZoom: 19,
      attribution: 'Tiles &copy; Esri',
    }
  );

  const osmLayer = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19,
    attribution: '&copy; OpenStreetMap contributors',
  });

  const baseLayers = {
    'Google Đường phố': googleRoadLayer,
    'Google Vệ tinh': googleHybridLayer,
    'Esri Đường phố': esriStreetLayer,
    OpenStreetMap: osmLayer,
  };

  // Tự động dự phòng nếu nguồn tile bị lỗi hoặc bị chặn DNS trên mạng người dùng
  const fallbackOrder = [googleRoadLayer, esriStreetLayer, osmLayer];
  const failedLayers = new Set();
  let activeBaseLayer = googleRoadLayer;
  let baseTileErrors = 0;
  let userPickedLayer = false;

  activeBaseLayer.addTo(map);
  L.control
    .layers(baseLayers, null, { position: 'bottomleft', collapsed: true })
    .addTo(map);

  map.on('baselayerchange', (e) => {
    activeBaseLayer = e.layer;
    baseTileErrors = 0;
    userPickedLayer = true;
  });

  fallbackOrder.forEach((layer) => {
    layer.on('tileload', () => {
      if (layer === activeBaseLayer) {
        baseTileErrors = 0;
      }
    });
    layer.on('tileerror', () => {
      if (layer !== activeBaseLayer || userPickedLayer) return;
      baseTileErrors += 1;
      if (baseTileErrors >= 4) {
        failedLayers.add(layer);
        const nextLayer = fallbackOrder.find((cand) => !failedLayers.has(cand));
        if (nextLayer) {
          if (map.hasLayer(layer)) map.removeLayer(layer);
          activeBaseLayer = nextLayer;
          baseTileErrors = 0;
          nextLayer.addTo(map);
        }
      }
    });
  });

  const state = {
    vehicles: new Map(),
    markers: new Map(),
    headings: new Map(),
    dailyPoints: new Map(),
    animations: new Map(),
    selectedVehicleId: null,
    gatewayMarker: null,
    gatewayConfig: { offline_timeout_s: 45 },
    serverClockOffsetMs: 0,

    // Map display options
    colorMode: 'speed', // 'speed' | 'rssi'
    showWaypoints: true,
    autoFollow: true,

    // Live trail layers (separated cleanly from history playback layers)
    liveTrailLayerGroup: L.layerGroup().addTo(map),
    liveWaypointLayerGroup: L.layerGroup().addTo(map),

    // History playback state & layers
    isHistoryMode: false,
    historyPoints: [],
    historyBaseLayer: L.layerGroup().addTo(map),
    historyTrailLayer: L.layerGroup().addTo(map),
    historyWaypointLayer: L.layerGroup().addTo(map),
    playbackMarker: null,
    playbackIndex: 0,
    playbackPlaying: false,
    playbackSpeed: 1,
    playbackTimer: null,
    playbackHeading: 0,

    todayVnDate: getTodayVnDate(),
    ws: null,
    wsPingTimer: null,
    wsReconnectTimer: null,
  };

  // DOM references
  const elSidebar = document.getElementById('sidebar');
  const elSidebarBackdrop = document.getElementById('sidebar-backdrop');
  const elBtnToggleSidebar = document.getElementById('btn-toggle-sidebar');
  const elBtnCloseSidebar = document.getElementById('btn-close-sidebar');

  const elBtnTabLive = document.getElementById('btn-tab-live');
  const elBtnTabHistory = document.getElementById('btn-tab-history');
  const elPanelLive = document.getElementById('panel-live');
  const elPanelHistory = document.getElementById('panel-history');

  const elWsStatus = document.getElementById('ws-status');
  const elHeaderInfo = document.getElementById('header-session-info');
  const elVehicleCount = document.getElementById('vehicle-count');
  const elVehicleList = document.getElementById('vehicle-list');

  // HUD elements
  const elHudTitle = document.getElementById('hud-vehicle-title');
  const elHudCycleBadge = document.getElementById('hud-cycle-badge');
  const elHudElapsed = document.getElementById('hud-elapsed');
  const elHudCycleBar = document.getElementById('hud-cycle-bar');
  const elHudTimeoutLabel = document.getElementById('hud-timeout-label');
  const elHudSpeed = document.getElementById('hud-speed');
  const elHudAvgSpeed = document.getElementById('hud-avg-speed');
  const elHudDistance = document.getElementById('hud-distance');
  const elHudHeading = document.getElementById('hud-heading');
  const elHudPackets = document.getElementById('hud-packets');
  const elHudRf = document.getElementById('hud-rf');

  // Map toolbar buttons
  const elBtnColorSpeed = document.getElementById('btn-color-speed');
  const elBtnColorRssi = document.getElementById('btn-color-rssi');
  const elBtnToggleWaypoints = document.getElementById('btn-toggle-waypoints');
  const elBtnToggleFollow = document.getElementById('btn-toggle-follow');
  const elBtnFitBounds = document.getElementById('btn-fit-bounds');
  const elMapLegend = document.getElementById('map-legend');

  // History & Playback elements
  const elHistoryVehicle = document.getElementById('history-vehicle');
  const elHistoryDate = document.getElementById('history-date');
  const elBtnHistory = document.getElementById('btn-load-history');
  const elBtnLive = document.getElementById('btn-live-mode');
  const elModeBadge = document.getElementById('mode-badge');
  const elHistorySummary = document.getElementById('history-summary');
  const elPlaybackControls = document.getElementById('playback-controls');
  const elPbSlider = document.getElementById('pb-slider');
  const elBtnPbPlay = document.getElementById('btn-pb-play');
  const elBtnPbReset = document.getElementById('btn-pb-reset');

  elHistoryDate.value = state.todayVnDate;

  // ---------------- Utility Functions ----------------

  function getTodayVnDate() {
    const vnMs = Date.now() + 7 * 60 * 60 * 1000;
    return new Date(vnMs).toISOString().slice(0, 10);
  }

  function escapeHtml(raw) {
    return String(raw ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatVnHms(point) {
    if (point && point.received_at_vn) {
      const parts = String(point.received_at_vn).split(' ');
      if (parts[1]) return parts[1];
    }
    if (point && point.received_at) {
      const ms = Date.parse(point.received_at);
      if (Number.isFinite(ms)) {
        return new Date(ms + 7 * 3600 * 1000).toISOString().slice(11, 19);
      }
    }
    return '--:--:--';
  }

  function haversineMeters(lat1, lng1, lat2, lng2) {
    const r = 6371000;
    const phi1 = (lat1 * Math.PI) / 180;
    const phi2 = (lat2 * Math.PI) / 180;
    const dPhi = ((lat2 - lat1) * Math.PI) / 180;
    const dLambda = ((lng2 - lng1) * Math.PI) / 180;
    const a =
      Math.sin(dPhi / 2) ** 2 +
      Math.cos(phi1) * Math.cos(phi2) * Math.sin(dLambda / 2) ** 2;
    return r * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(Math.max(0, 1 - a)));
  }

  function computeBearingDeg(lat1, lng1, lat2, lng2) {
    const phi1 = (lat1 * Math.PI) / 180;
    const phi2 = (lat2 * Math.PI) / 180;
    const dLambda = ((lng2 - lng1) * Math.PI) / 180;
    const y = Math.sin(dLambda) * Math.cos(phi2);
    const x =
      Math.cos(phi1) * Math.sin(phi2) -
      Math.sin(phi1) * Math.cos(phi2) * Math.cos(dLambda);
    const theta = (Math.atan2(y, x) * 180) / Math.PI;
    return (theta + 360) % 360;
  }

  function headingToCompassVi(deg) {
    if (deg === null || deg === undefined || Number.isNaN(deg)) return '--';
    const dirs = [
      'Bắc',
      'Đông Bắc',
      'Đông',
      'Đông Nam',
      'Nam',
      'Tây Nam',
      'Tây',
      'Tây Bắc',
    ];
    const idx = Math.round(((deg % 360) / 45)) % 8;
    return `${dirs[idx]} (${Math.round(deg)}°)`;
  }

  function computeLatestHeadingFromPoints(points) {
    if (!points || points.length < 2) return 0;
    for (let i = points.length - 1; i >= 1; i--) {
      const a = points[i - 1];
      const b = points[i];
      if (haversineMeters(a.lat, a.lng, b.lat, b.lng) >= 3.0) {
        return computeBearingDeg(a.lat, a.lng, b.lat, b.lng);
      }
    }
    return 0;
  }

  function getPointColor(point) {
    if (state.colorMode === 'rssi') {
      const rssi = Number(point.rssi ?? -120);
      if (rssi >= -85) return '#16a34a';
      if (rssi >= -105) return '#f59e0b';
      return '#dc2626';
    }
    const spd = Number(point.filtered_speed_kmh ?? 0);
    if (spd > 60) return '#dc2626';
    if (spd >= 40) return '#f97316';
    return '#2563eb';
  }

  function isGapSegment(prevPt, currPt) {
    if (Number(currPt.lost_packets_before || 0) > 0) {
      return { isGap: true, dtSec: null };
    }
    const t1 = Date.parse(prevPt.received_at || '');
    const t2 = Date.parse(currPt.received_at || '');
    if (Number.isFinite(t1) && Number.isFinite(t2)) {
      const dtSec = (t2 - t1) / 1000;
      return { isGap: dtSec > GAP_THRESHOLD_S, dtSec };
    }
    return { isGap: false, dtSec: null };
  }

  // ---------------- Sidebar & Tab Controls ----------------

  function openMobileSidebar() {
    elSidebar.classList.remove('-translate-x-full');
    elSidebarBackdrop.classList.remove('hidden');
  }

  function closeMobileSidebar() {
    elSidebar.classList.add('-translate-x-full');
    elSidebarBackdrop.classList.add('hidden');
  }

  function activateSidebarTab(tabName) {
    if (tabName === 'history') {
      elBtnTabHistory.className =
        'py-2.5 px-3 text-xs font-semibold border-b-2 border-blue-600 text-blue-700 bg-white transition';
      elBtnTabLive.className =
        'py-2.5 px-3 text-xs font-semibold border-b-2 border-transparent text-slate-500 hover:text-slate-700 transition';
      elPanelLive.classList.add('hidden');
      elPanelHistory.classList.remove('hidden');
    } else {
      elBtnTabLive.className =
        'py-2.5 px-3 text-xs font-semibold border-b-2 border-blue-600 text-blue-700 bg-white transition';
      elBtnTabHistory.className =
        'py-2.5 px-3 text-xs font-semibold border-b-2 border-transparent text-slate-500 hover:text-slate-700 transition';
      elPanelHistory.classList.add('hidden');
      elPanelLive.classList.remove('hidden');
    }
  }

  // ---------------- Legend & Toolbar UI ----------------

  function renderLegend() {
    const colorRows =
      state.colorMode === 'rssi'
        ? `
          <div class="flex items-center gap-2"><span class="w-4 h-1 bg-green-600 rounded inline-block"></span><span>RSSI &ge; -85 dBm (Mạnh)</span></div>
          <div class="flex items-center gap-2"><span class="w-4 h-1 bg-amber-500 rounded inline-block"></span><span>RSSI -85 đến -105 dBm</span></div>
          <div class="flex items-center gap-2"><span class="w-4 h-1 bg-red-600 rounded inline-block"></span><span>RSSI &lt; -105 dBm (Yếu)</span></div>
        `
        : `
          <div class="flex items-center gap-2"><span class="w-4 h-1 bg-blue-600 rounded inline-block"></span><span>Vận tốc &lt; 40 km/h</span></div>
          <div class="flex items-center gap-2"><span class="w-4 h-1 bg-orange-500 rounded inline-block"></span><span>Vận tốc 40–60 km/h</span></div>
          <div class="flex items-center gap-2"><span class="w-4 h-1 bg-red-600 rounded inline-block"></span><span>Vận tốc &gt; 60 km/h</span></div>
        `;

    elMapLegend.innerHTML = `
      <div class="font-semibold text-slate-700">Chú giải bản đồ</div>
      ${colorRows}
      <div class="flex items-center gap-2">
        <span class="w-4 border-t-2 border-dashed border-slate-500 inline-block"></span>
        <span>Mất gói / Gián đoạn (&gt; 25s)</span>
      </div>
      <div class="pt-1 border-t border-slate-200 flex items-center gap-2.5 text-[10px] text-slate-600">
        <span class="inline-flex items-center gap-1"><span class="w-2.5 h-2.5 rounded-full bg-green-600 inline-block"></span>Chạy</span>
        <span class="inline-flex items-center gap-1"><span class="w-2.5 h-2.5 rounded-full bg-yellow-500 inline-block"></span>Dừng</span>
        <span class="inline-flex items-center gap-1"><span class="w-2.5 h-2.5 rounded-full bg-red-600 inline-block"></span>Mất sóng</span>
      </div>
    `;
  }

  function updateToolbarButtons() {
    if (state.colorMode === 'speed') {
      elBtnColorSpeed.className = 'px-2.5 py-1 rounded-md font-medium bg-blue-600 text-white transition';
      elBtnColorRssi.className = 'px-2.5 py-1 rounded-md font-medium text-slate-700 hover:bg-slate-100 transition';
    } else {
      elBtnColorRssi.className = 'px-2.5 py-1 rounded-md font-medium bg-blue-600 text-white transition';
      elBtnColorSpeed.className = 'px-2.5 py-1 rounded-md font-medium text-slate-700 hover:bg-slate-100 transition';
    }

    elBtnToggleWaypoints.textContent = state.showWaypoints ? 'Mốc 15s: Bật' : 'Mốc 15s: Tắt';
    elBtnToggleWaypoints.className = state.showWaypoints
      ? 'px-2.5 py-1.5 rounded-lg bg-blue-600 text-white shadow border border-blue-700 text-xs font-medium transition'
      : 'px-2.5 py-1.5 rounded-lg bg-white/95 text-slate-700 shadow border border-slate-200 text-xs font-medium transition';

    elBtnToggleFollow.textContent = state.autoFollow ? 'Bám xe: Bật' : 'Bám xe: Tắt';
    elBtnToggleFollow.className = state.autoFollow
      ? 'px-2.5 py-1.5 rounded-lg bg-emerald-600 text-white shadow border border-emerald-700 text-xs font-medium transition'
      : 'px-2.5 py-1.5 rounded-lg bg-white/95 text-slate-700 shadow border border-slate-200 text-xs font-medium transition';

    renderLegend();
  }

  // ---------------- Markers, Arrows & Waypoints ----------------

  function buildDirectionalVehicleIcon(status, headingDeg = 0) {
    const meta = STATUS_META[status] || STATUS_META.OFFLINE;
    const deg = Math.round(headingDeg || 0);
    return L.divIcon({
      className: 'vehicle-dot-wrapper',
      html: `
        <div class="vehicle-heading-badge" style="background-color:${meta.color}">
          <svg class="vehicle-heading-arrow" style="transform: rotate(${deg}deg);" viewBox="0 0 24 24" fill="white">
            <path d="M12 2L19 20L12 16.5L5 20L12 2Z" />
          </svg>
        </div>
      `,
      iconSize: [34, 34],
      iconAnchor: [17, 17],
      popupAnchor: [0, -17],
    });
  }

  function buildDirectionArrowIcon(bearingDeg, color) {
    const deg = Math.round(bearingDeg || 0);
    return L.divIcon({
      className: 'trail-arrow-wrapper',
      html: `
        <div style="width:14px;height:14px;display:flex;align-items:center;justify-content:center;transform:rotate(${deg}deg);">
          <svg width="11" height="11" viewBox="0 0 12 12">
            <path d="M6 1L10.5 10.5L6 8.2L1.5 10.5L6 1Z" fill="${color}" stroke="#ffffff" stroke-width="0.9"/>
          </svg>
        </div>
      `,
      iconSize: [14, 14],
      iconAnchor: [7, 7],
    });
  }

  function buildWaypointPopup(pt) {
    const hms = formatVnHms(pt);
    const gwDist =
      pt.distance_to_gw_m !== null && pt.distance_to_gw_m !== undefined
        ? `${Number(pt.distance_to_gw_m).toFixed(1)} m`
        : '--';
    const lostLine =
      Number(pt.lost_packets_before || 0) > 0
        ? `<div class="text-rose-600 font-semibold">Mất trước gói này: ${escapeHtml(pt.lost_packets_before)} gói</div>`
        : '';

    return `
      <div class="text-xs space-y-1 min-w-[175px]">
        <div class="font-bold text-slate-900">Mốc 15s &bull; Seq #${escapeHtml(pt.seq)}</div>
        <div>Thời gian: <strong>${escapeHtml(hms)}</strong></div>
        <div>Vận tốc: <strong>${Number(pt.filtered_speed_kmh || 0).toFixed(1)} km/h</strong></div>
        <div>RSSI / SNR: <strong>${escapeHtml(pt.rssi)} dBm / ${escapeHtml(pt.snr ?? '--')} dB</strong></div>
        <div>Cách Gateway: <strong>${escapeHtml(gwDist)}</strong></div>
        ${lostLine}
      </div>
    `;
  }

  function createWaypointMarker(pt) {
    const color = getPointColor(pt);
    const marker = L.circleMarker([pt.lat, pt.lng], {
      radius: 4.5,
      color: '#ffffff',
      weight: 1.5,
      fillColor: color,
      fillOpacity: 0.95,
    });
    marker.bindPopup(buildWaypointPopup(pt));
    return marker;
  }

  function drawTrailSegment(prevPt, currPt, trailLayer, showArrow = true) {
    const gapInfo = isGapSegment(prevPt, currPt);
    if (gapInfo.isGap) {
      const lostCount = Number(currPt.lost_packets_before || 0);
      const dtText =
        gapInfo.dtSec !== null ? `gián đoạn ${Math.round(gapInfo.dtSec)}s` : 'đứt quãng';
      const line = L.polyline(
        [
          [prevPt.lat, prevPt.lng],
          [currPt.lat, currPt.lng],
        ],
        {
          color: '#64748b',
          weight: 3.5,
          opacity: 0.85,
          dashArray: '8, 7',
        }
      );
      line.bindTooltip(
        lostCount > 0 ? `Rớt ${lostCount} gói (${dtText})` : `Mất nhịp (${dtText})`,
        { sticky: true }
      );
      trailLayer.addLayer(line);
    } else {
      const segColor = getPointColor(currPt);
      const line = L.polyline(
        [
          [prevPt.lat, prevPt.lng],
          [currPt.lat, currPt.lng],
        ],
        {
          color: segColor,
          weight: 4.5,
          opacity: 0.9,
        }
      );
      trailLayer.addLayer(line);
    }

    if (showArrow && haversineMeters(prevPt.lat, prevPt.lng, currPt.lat, currPt.lng) >= 2.0) {
      const bearing = computeBearingDeg(prevPt.lat, prevPt.lng, currPt.lat, currPt.lng);
      const midLat = (prevPt.lat + currPt.lat) / 2;
      const midLng = (prevPt.lng + currPt.lng) / 2;
      const arrowColor = gapInfo.isGap ? '#475569' : getPointColor(currPt);
      const arrow = L.marker([midLat, midLng], {
        icon: buildDirectionArrowIcon(bearing, arrowColor),
        interactive: false,
        keyboard: false,
      });
      trailLayer.addLayer(arrow);
    }
  }

  function buildVehiclePopup(v) {
    const meta = STATUS_META[v.status] || STATUS_META.OFFLINE;
    const gpsText = v.last_gps_fix === 1 ? 'GPS Tốt' : 'Mất GPS';
    const rssiText = v.last_rssi !== null && v.last_rssi !== undefined ? `${v.last_rssi} dBm` : '--';
    const snrText = v.last_snr !== null && v.last_snr !== undefined ? `${v.last_snr} dB` : '--';
    const heading = state.headings.get(v.vehicle_id);
    return `
      <div class="text-xs space-y-1 min-w-[190px]">
        <div class="font-bold text-slate-900 text-sm">${escapeHtml(v.name)} (#${escapeHtml(v.vehicle_id)})</div>
        <div>Trạng thái: <strong>${escapeHtml(meta.label)}</strong></div>
        <div>Vận tốc: <strong>${Number(v.last_speed_kmh || 0).toFixed(1)} km/h</strong> (TB: ${Number(v.today_avg_speed_kmh || 0).toFixed(1)} km/h)</div>
        <div>Hướng đi: <strong>${escapeHtml(headingToCompassVi(heading))}</strong></div>
        <div>Quãng đường hôm nay: <strong>${Number(v.today_distance_km || 0).toFixed(3)} km</strong></div>
        <div>Tín hiệu: RSSI ${escapeHtml(rssiText)} | SNR ${escapeHtml(snrText)}</div>
        <div>GPS: <strong>${gpsText}</strong> | Seq: ${escapeHtml(v.last_seq ?? '--')}</div>
        <div class="text-slate-500">Cập nhật: ${escapeHtml(v.last_seen_vn || '--')}</div>
      </div>
    `;
  }

  function animateMarkerTo(animKey, marker, targetLatLng, durationMs = 1600) {
    const existingAnim = state.animations.get(animKey);
    if (existingAnim) {
      cancelAnimationFrame(existingAnim);
    }

    const start = marker.getLatLng();
    if (
      Math.abs(start.lat - targetLatLng[0]) < 1e-7 &&
      Math.abs(start.lng - targetLatLng[1]) < 1e-7
    ) {
      return;
    }

    const startTime = performance.now();
    function step(now) {
      const progress = Math.min(1, (now - startTime) / durationMs);
      const eased = 1 - Math.pow(1 - progress, 3);
      const lat = start.lat + (targetLatLng[0] - start.lat) * eased;
      const lng = start.lng + (targetLatLng[1] - start.lng) * eased;
      marker.setLatLng([lat, lng]);
      if (progress < 1) {
        const frameId = requestAnimationFrame(step);
        state.animations.set(animKey, frameId);
      } else {
        state.animations.delete(animKey);
      }
    }

    const frameId = requestAnimationFrame(step);
    state.animations.set(animKey, frameId);
  }

  // ---------------- Live Trails & Vehicle Markers ----------------

  function rebuildAllLiveTrails() {
    state.liveTrailLayerGroup.clearLayers();
    state.liveWaypointLayerGroup.clearLayers();

    if (state.isHistoryMode) {
      if (map.hasLayer(state.liveTrailLayerGroup)) map.removeLayer(state.liveTrailLayerGroup);
      if (map.hasLayer(state.liveWaypointLayerGroup)) map.removeLayer(state.liveWaypointLayerGroup);
      return;
    }

    if (!map.hasLayer(state.liveTrailLayerGroup)) {
      state.liveTrailLayerGroup.addTo(map);
    }
    if (state.showWaypoints && !map.hasLayer(state.liveWaypointLayerGroup)) {
      state.liveWaypointLayerGroup.addTo(map);
    } else if (!state.showWaypoints && map.hasLayer(state.liveWaypointLayerGroup)) {
      map.removeLayer(state.liveWaypointLayerGroup);
    }

    for (const points of state.dailyPoints.values()) {
      const arrowStride = points.length > 100 ? Math.ceil(points.length / 80) : 1;
      for (let i = 0; i < points.length; i++) {
        const pt = points[i];
        state.liveWaypointLayerGroup.addLayer(createWaypointMarker(pt));
        if (i > 0) {
          drawTrailSegment(
            points[i - 1],
            pt,
            state.liveTrailLayerGroup,
            i % arrowStride === 0 || i === points.length - 1
          );
        }
      }
    }
  }

  function appendLiveTrailPoint(vehicleId, pt) {
    const points = state.dailyPoints.get(vehicleId) || [];
    const prev = points.length > 0 ? points[points.length - 1] : null;
    points.push(pt);
    state.dailyPoints.set(vehicleId, points);

    if (prev && haversineMeters(prev.lat, prev.lng, pt.lat, pt.lng) >= 3.0) {
      state.headings.set(vehicleId, computeBearingDeg(prev.lat, prev.lng, pt.lat, pt.lng));
    }

    if (!state.isHistoryMode) {
      state.liveWaypointLayerGroup.addLayer(createWaypointMarker(pt));
      if (prev) {
        drawTrailSegment(prev, pt, state.liveTrailLayerGroup, true);
      }
    }
  }

  function updateVehicleMarker(vehicle, shouldPan = false) {
    if (vehicle.last_lat === null || vehicle.last_lng === null) {
      return;
    }
    const target = [vehicle.last_lat, vehicle.last_lng];
    const heading = state.headings.get(vehicle.vehicle_id) || 0;
    let marker = state.markers.get(vehicle.vehicle_id);

    if (!marker) {
      marker = L.marker(target, {
        icon: buildDirectionalVehicleIcon(vehicle.status, heading),
      });
      marker.bindPopup(buildVehiclePopup(vehicle));
      marker.on('click', () => selectVehicle(vehicle.vehicle_id, false));
      state.markers.set(vehicle.vehicle_id, marker);
      if (!state.isHistoryMode) {
        marker.addTo(map);
      }
    } else {
      marker.setIcon(buildDirectionalVehicleIcon(vehicle.status, heading));
      marker.setPopupContent(buildVehiclePopup(vehicle));
      animateMarkerTo(`live-${vehicle.vehicle_id}`, marker, target, 1600);
    }

    if (state.isHistoryMode && map.hasLayer(marker)) {
      map.removeLayer(marker);
    } else if (!state.isHistoryMode && !map.hasLayer(marker)) {
      marker.addTo(map);
    }

    if (
      shouldPan &&
      !state.isHistoryMode &&
      state.autoFollow &&
      state.selectedVehicleId === vehicle.vehicle_id
    ) {
      map.panTo(target, { animate: true, duration: 0.9 });
    }
  }

  // ---------------- Live HUD & 1-Second Heartbeat ----------------

  function renderLiveHud() {
    const vid = state.selectedVehicleId;
    const v = vid !== null ? state.vehicles.get(vid) : null;
    const timeoutS = Number(state.gatewayConfig?.offline_timeout_s || 45);
    elHudTimeoutLabel.textContent = `${timeoutS}s (Mất sóng)`;

    if (!v) {
      elHudTitle.textContent = 'Chưa chọn phương tiện';
      elHudCycleBadge.textContent = 'Chờ dữ liệu';
      elHudCycleBadge.className = 'px-2 py-0.5 rounded-full text-[11px] font-semibold bg-slate-200 text-slate-600';
      elHudElapsed.textContent = '--';
      elHudCycleBar.style.width = '0%';
      elHudSpeed.textContent = '0.0 km/h';
      elHudAvgSpeed.textContent = '0.0 km/h';
      elHudDistance.textContent = '0.000 km';
      elHudHeading.textContent = '--';
      elHudPackets.textContent = '0 gói';
      elHudRf.textContent = '--';
      return;
    }

    elHudTitle.textContent = `${v.name} (#${v.vehicle_id})`;
    elHudSpeed.textContent = `${Number(v.last_speed_kmh || 0).toFixed(1)} km/h`;
    elHudAvgSpeed.textContent = `${Number(v.today_avg_speed_kmh || 0).toFixed(1)} km/h`;
    elHudDistance.textContent = `${Number(v.today_distance_km || 0).toFixed(3)} km`;
    elHudHeading.textContent = headingToCompassVi(state.headings.get(v.vehicle_id));
    elHudPackets.textContent = `${Number(v.today_packet_count || 0)} gói`;

    const rssiStr = v.last_rssi !== null && v.last_rssi !== undefined ? `${v.last_rssi} dBm` : '--';
    const snrStr = v.last_snr !== null && v.last_snr !== undefined ? `${v.last_snr} dB` : '--';
    elHudRf.textContent = `${rssiStr} / ${snrStr}`;

    const lastSeenMs = Date.parse(v.last_seen_at || '');
    if (!Number.isFinite(lastSeenMs)) {
      elHudElapsed.textContent = '--';
      return;
    }

    const nowServerMs = Date.now() + state.serverClockOffsetMs;
    const elapsedSec = Math.max(0, Math.floor((nowServerMs - lastSeenMs) / 1000));
    elHudElapsed.textContent = `Cập nhật ${elapsedSec}s trước`;

    if (v.status === 'OFFLINE' || elapsedSec >= timeoutS) {
      elHudCycleBadge.textContent = 'Mất tín hiệu';
      elHudCycleBadge.className = 'px-2 py-0.5 rounded-full text-[11px] font-semibold bg-red-100 text-red-800 border border-red-200';
      elHudCycleBar.className = 'h-full bg-red-600 transition-all duration-300';
      elHudCycleBar.style.width = '100%';
    } else if (elapsedSec >= 19) {
      elHudCycleBadge.textContent = 'Cảnh báo trễ gói';
      elHudCycleBadge.className = 'px-2 py-0.5 rounded-full text-[11px] font-semibold bg-amber-100 text-amber-800 border border-amber-200';
      elHudCycleBar.className = 'h-full bg-amber-500 transition-all duration-300';
      const pct = Math.min(100, Math.round((elapsedSec / timeoutS) * 100));
      elHudCycleBar.style.width = `${pct}%`;
    } else {
      elHudCycleBadge.textContent = 'Nhịp 15s ổn định';
      elHudCycleBadge.className = 'px-2 py-0.5 rounded-full text-[11px] font-semibold bg-emerald-100 text-emerald-800 border border-emerald-200';
      elHudCycleBar.className = 'h-full bg-emerald-500 transition-all duration-300';
      const pct = Math.min(100, Math.round((elapsedSec / 15) * 100));
      elHudCycleBar.style.width = `${pct}%`;
    }
  }

  function selectVehicle(vehicleId, panMap = true) {
    state.selectedVehicleId = vehicleId;
    renderVehicleList();
    renderLiveHud();

    const vehicle = state.vehicles.get(vehicleId);
    if (panMap && vehicle && vehicle.last_lat !== null && vehicle.last_lng !== null) {
      if (state.isHistoryMode) {
        exitHistoryMode();
      }
      map.panTo([vehicle.last_lat, vehicle.last_lng], { animate: true });
      const marker = state.markers.get(vehicleId);
      if (marker) marker.openPopup();
    }
  }

  function renderVehicleList() {
    const items = Array.from(state.vehicles.values()).sort(
      (a, b) => a.vehicle_id - b.vehicle_id
    );
    elVehicleCount.textContent = `${items.length} xe`;

    if (items.length > 0 && (state.selectedVehicleId === null || !state.vehicles.has(state.selectedVehicleId))) {
      state.selectedVehicleId = items[0].vehicle_id;
    }

    const prevSelectedHist = elHistoryVehicle.value;
    elHistoryVehicle.innerHTML = '<option value="">-- Chọn xe --</option>';
    for (const v of items) {
      const opt = document.createElement('option');
      opt.value = String(v.vehicle_id);
      opt.textContent = `${v.name} (#${v.vehicle_id})`;
      elHistoryVehicle.appendChild(opt);
    }
    if (prevSelectedHist && state.vehicles.has(Number(prevSelectedHist))) {
      elHistoryVehicle.value = prevSelectedHist;
    } else if (!prevSelectedHist && items.length > 0) {
      elHistoryVehicle.value = String(items[0].vehicle_id);
    }

    if (items.length === 0) {
      elVehicleList.innerHTML =
        '<p class="text-sm text-slate-400 italic">Chưa có phương tiện nào gửi tín hiệu.</p>';
      renderLiveHud();
      return;
    }

    elVehicleList.innerHTML = items
      .map((v) => {
        const meta = STATUS_META[v.status] || STATUS_META.OFFLINE;
        const isSelected = v.vehicle_id === state.selectedVehicleId;
        const gpsOk = v.last_gps_fix === 1;
        const gpsBadge = gpsOk
          ? '<span class="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 border border-emerald-200">GPS OK</span>'
          : '<span class="px-1.5 py-0.5 rounded bg-orange-50 text-orange-700 border border-orange-200">Mất GPS</span>';
        const rssiText =
          v.last_rssi !== null && v.last_rssi !== undefined ? `${v.last_rssi} dBm` : '--';

        return `
          <div
            data-vehicle-id="${escapeHtml(v.vehicle_id)}"
            class="vehicle-card cursor-pointer rounded-xl border ${
              isSelected
                ? 'border-blue-500 bg-blue-50/50 ring-1 ring-blue-500/40'
                : 'border-slate-200 hover:border-blue-400 hover:bg-slate-50'
            } p-3 transition"
          >
            <div class="flex items-center justify-between gap-2 mb-1.5">
              <div>
                <div class="font-semibold text-sm text-slate-900">${escapeHtml(v.name)}</div>
                <div class="text-[11px] text-slate-500">ID: ${escapeHtml(v.vehicle_id)} &bull; Seq: ${escapeHtml(v.last_seq ?? '--')}</div>
              </div>
              <span class="px-2 py-0.5 rounded-full text-[11px] font-medium border ${meta.badgeClass}">
                ${escapeHtml(meta.label)}
              </span>
            </div>

            <div class="flex items-center justify-between text-xs text-slate-700 mb-1.5">
              <span><strong>${Number(v.last_speed_kmh || 0).toFixed(1)} km/h</strong></span>
              <span>${Number(v.today_distance_km || 0).toFixed(3)} km</span>
              <span>${escapeHtml(v.today_packet_count || 0)} gói</span>
            </div>

            <div class="flex items-center justify-between text-[11px] text-slate-500">
              <div class="flex items-center gap-1.5">
                ${gpsBadge}
                <span>${escapeHtml(rssiText)}</span>
              </div>
              <span>${escapeHtml(v.last_seen_vn || '--')}</span>
            </div>
          </div>
        `;
      })
      .join('');

    elVehicleList.querySelectorAll('.vehicle-card').forEach((card) => {
      card.addEventListener('click', () => {
        const vid = Number(card.getAttribute('data-vehicle-id'));
        selectVehicle(vid, true);
        if (window.innerWidth < 1024) {
          closeMobileSidebar();
        }
      });
    });

    renderLiveHud();
  }

  // ---------------- Gateway & Initial Fetch ----------------

  function renderGateway(cfg) {
    state.gatewayConfig = cfg;
    elHeaderInfo.textContent = `Phiên: ${cfg.session_tag} • SF${cfg.sf} • BW ${cfg.bw_khz} kHz • Timeout ${cfg.offline_timeout_s}s`;

    const icon = L.divIcon({
      className: 'vehicle-dot-wrapper',
      html: '<div class="gateway-marker">GW</div>',
      iconSize: [30, 30],
      iconAnchor: [15, 15],
      popupAnchor: [0, -15],
    });
    const popupHtml = `
      <div class="text-xs space-y-1">
        <div class="font-bold text-blue-800">Trạm Gateway LoRa</div>
        <div>Tọa độ: ${Number(cfg.gw_lat).toFixed(6)}, ${Number(cfg.gw_lng).toFixed(6)}</div>
        <div>Phiên đo: <strong>${escapeHtml(cfg.session_tag)}</strong></div>
        <div>Cấu hình: SF${escapeHtml(cfg.sf)} / ${escapeHtml(cfg.bw_khz)} kHz</div>
      </div>
    `;

    if (!state.gatewayMarker) {
      state.gatewayMarker = L.marker([cfg.gw_lat, cfg.gw_lng], { icon }).addTo(map);
      state.gatewayMarker.bindPopup(popupHtml);
    } else {
      state.gatewayMarker.setLatLng([cfg.gw_lat, cfg.gw_lng]);
      state.gatewayMarker.setPopupContent(popupHtml);
    }
    renderLiveHud();
  }

  async function loadGatewayConfig() {
    try {
      const res = await fetch('/api/gateway-location');
      if (!res.ok) return;
      const cfg = await res.json();
      renderGateway(cfg);
      if (state.vehicles.size === 0) {
        map.setView([cfg.gw_lat, cfg.gw_lng], 16);
      }
    } catch (err) {
      console.error('Lỗi tải cấu hình gateway:', err);
    }
  }

  async function loadVehicleTodayPath(vehicleId) {
    try {
      const params = new URLSearchParams({
        vehicle_id: String(vehicleId),
        date: state.todayVnDate,
      });
      const res = await fetch(`/api/history?${params.toString()}`);
      if (!res.ok) return;
      const data = await res.json();
      const points = data.points || [];
      state.dailyPoints.set(vehicleId, points);
      state.headings.set(vehicleId, computeLatestHeadingFromPoints(points));
    } catch (err) {
      console.error('Lỗi tải lộ trình trong ngày:', err);
    }
  }

  async function loadInitialVehicles() {
    try {
      const res = await fetch('/api/vehicles');
      if (!res.ok) return;
      const data = await res.json();
      if (data.server_time_utc) {
        const srvMs = Date.parse(data.server_time_utc);
        if (Number.isFinite(srvMs)) {
          state.serverClockOffsetMs = srvMs - Date.now();
        }
      }
      if (data.vn_date) {
        state.todayVnDate = data.vn_date;
        elHistoryDate.value = data.vn_date;
      }

      const vehicles = data.vehicles || [];
      await Promise.all(vehicles.map((v) => loadVehicleTodayPath(v.vehicle_id)));

      for (const v of vehicles) {
        state.vehicles.set(v.vehicle_id, v);
        updateVehicleMarker(v, false);
      }
      rebuildAllLiveTrails();
      renderVehicleList();
      fitActiveBounds();
    } catch (err) {
      console.error('Lỗi tải danh sách xe:', err);
    }
  }

  function fitActiveBounds() {
    const bounds = [];
    if (state.isHistoryMode) {
      for (const p of state.historyPoints) {
        bounds.push([p.lat, p.lng]);
      }
    } else {
      for (const points of state.dailyPoints.values()) {
        for (const p of points) {
          bounds.push([p.lat, p.lng]);
        }
      }
      for (const v of state.vehicles.values()) {
        if (v.last_lat !== null && v.last_lng !== null) {
          bounds.push([v.last_lat, v.last_lng]);
        }
      }
    }

    if (state.gatewayConfig && state.gatewayConfig.gw_lat !== undefined) {
      bounds.push([state.gatewayConfig.gw_lat, state.gatewayConfig.gw_lng]);
    }

    if (bounds.length > 0) {
      map.fitBounds(bounds, { padding: [50, 50], maxZoom: 17 });
    }
  }

  // ---------------- History & Black-Box Playback ----------------

  function pausePlayback() {
    state.playbackPlaying = false;
    if (state.playbackTimer) {
      clearTimeout(state.playbackTimer);
      state.playbackTimer = null;
    }
    elBtnPbPlay.textContent = 'Phát';
    elBtnPbPlay.className =
      'flex-1 bg-blue-600 hover:bg-blue-700 text-white text-xs font-semibold py-2 px-3 rounded-lg transition';
  }

  function clearPlaybackLayers() {
    const pbAnim = state.animations.get('playback');
    if (pbAnim) {
      cancelAnimationFrame(pbAnim);
      state.animations.delete('playback');
    }
    state.historyBaseLayer.clearLayers();
    state.historyTrailLayer.clearLayers();
    state.historyWaypointLayer.clearLayers();
    if (state.playbackMarker && map.hasLayer(state.playbackMarker)) {
      map.removeLayer(state.playbackMarker);
    }
    state.playbackMarker = null;
  }

  function renderPlaybackAtIndex(index, animateStep = false) {
    const pts = state.historyPoints;
    if (!pts || pts.length === 0) return;

    const clamped = Math.max(0, Math.min(pts.length - 1, index));
    state.playbackIndex = clamped;
    elPbSlider.value = String(clamped);
    document.getElementById('pb-step').textContent = `${clamped + 1} / ${pts.length}`;

    // Rebuild progressive trail from 0..clamped cleanly (handles forward/backward scrub)
    state.historyTrailLayer.clearLayers();
    state.historyWaypointLayer.clearLayers();

    if (state.showWaypoints && !map.hasLayer(state.historyWaypointLayer)) {
      state.historyWaypointLayer.addTo(map);
    } else if (!state.showWaypoints && map.hasLayer(state.historyWaypointLayer)) {
      map.removeLayer(state.historyWaypointLayer);
    }

    let cumDistM = 0;
    let heading = 0;
    const arrowStride = clamped > 100 ? Math.ceil(clamped / 80) : 1;

    for (let i = 0; i <= clamped; i++) {
      const pt = pts[i];
      if (i > 0) {
        cumDistM += Number(pt.step_distance_m || 0);
        if (haversineMeters(pts[i - 1].lat, pts[i - 1].lng, pt.lat, pt.lng) >= 3.0) {
          heading = computeBearingDeg(pts[i - 1].lat, pts[i - 1].lng, pt.lat, pt.lng);
        }
        drawTrailSegment(
          pts[i - 1],
          pt,
          state.historyTrailLayer,
          i % arrowStride === 0 || i === clamped
        );
      }
      state.historyWaypointLayer.addLayer(createWaypointMarker(pt));
    }

    state.playbackHeading = heading;
    const curr = pts[clamped];

    if (!state.playbackMarker) {
      state.playbackMarker = L.marker([curr.lat, curr.lng], {
        icon: buildDirectionalVehicleIcon('MOVING', heading),
      }).addTo(map);
    } else {
      const pbStatus = Number(curr.filtered_speed_kmh || 0) > 3.0 ? 'MOVING' : 'STOPPED';
      state.playbackMarker.setIcon(buildDirectionalVehicleIcon(pbStatus, heading));
      if (!map.hasLayer(state.playbackMarker)) {
        state.playbackMarker.addTo(map);
      }
      if (animateStep) {
        const stepDuration = Math.max(80, Math.min(850, Math.round(900 / state.playbackSpeed)));
        animateMarkerTo('playback', state.playbackMarker, [curr.lat, curr.lng], stepDuration);
      } else {
        const pbAnim = state.animations.get('playback');
        if (pbAnim) {
          cancelAnimationFrame(pbAnim);
          state.animations.delete('playback');
        }
        state.playbackMarker.setLatLng([curr.lat, curr.lng]);
      }
    }

    if (state.autoFollow) {
      map.panTo([curr.lat, curr.lng], { animate: animateStep });
    }

    document.getElementById('pb-time').textContent = formatVnHms(curr);
    document.getElementById('pb-seq').textContent = `#${curr.seq}`;
    document.getElementById('pb-speed').textContent = `${Number(curr.filtered_speed_kmh || 0).toFixed(1)} km/h`;
    document.getElementById('pb-distance').textContent = `${(cumDistM / 1000).toFixed(3)} km`;
    document.getElementById('pb-rf').textContent = `${curr.rssi} dBm / ${curr.snr ?? '--'} dB`;
    document.getElementById('pb-gw-dist').textContent =
      curr.distance_to_gw_m !== null && curr.distance_to_gw_m !== undefined
        ? `${Number(curr.distance_to_gw_m).toFixed(1)} m`
        : '--';
  }

  function scheduleNextPlaybackStep() {
    if (!state.playbackPlaying) return;
    if (state.playbackIndex >= state.historyPoints.length - 1) {
      pausePlayback();
      return;
    }
    const delayMs = Math.max(90, Math.round(1000 / state.playbackSpeed));
    state.playbackTimer = setTimeout(() => {
      if (!state.playbackPlaying) return;
      renderPlaybackAtIndex(state.playbackIndex + 1, true);
      scheduleNextPlaybackStep();
    }, delayMs);
  }

  function togglePlayback() {
    if (state.historyPoints.length === 0) return;
    if (state.playbackPlaying) {
      pausePlayback();
      return;
    }
    if (state.playbackIndex >= state.historyPoints.length - 1) {
      renderPlaybackAtIndex(0, false);
    }
    state.playbackPlaying = true;
    elBtnPbPlay.textContent = 'Tạm dừng';
    elBtnPbPlay.className =
      'flex-1 bg-amber-600 hover:bg-amber-700 text-white text-xs font-semibold py-2 px-3 rounded-lg transition';
    scheduleNextPlaybackStep();
  }

  function exitHistoryMode() {
    pausePlayback();
    clearPlaybackLayers();
    state.isHistoryMode = false;
    state.historyPoints = [];

    elHistorySummary.classList.add('hidden');
    elPlaybackControls.classList.add('hidden');
    elBtnLive.classList.add('hidden');
    elModeBadge.textContent = 'Trực tuyến';
    elModeBadge.className =
      'text-[11px] px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-700 font-medium';

    activateSidebarTab('live');

    for (const marker of state.markers.values()) {
      if (!map.hasLayer(marker)) {
        marker.addTo(map);
      }
    }
    rebuildAllLiveTrails();
    fitActiveBounds();
  }

  async function loadHistoryRoute() {
    const vehicleId = elHistoryVehicle.value;
    const dateStr = elHistoryDate.value || state.todayVnDate;
    if (!vehicleId) {
      alert('Vui lòng chọn mã phương tiện cần tra cứu.');
      return;
    }

    try {
      const params = new URLSearchParams({
        vehicle_id: vehicleId,
        date: dateStr,
      });
      const res = await fetch(`/api/history?${params.toString()}`);
      const data = await res.json();
      if (!res.ok) {
        alert(data.detail || 'Không thể tải lịch sử lộ trình.');
        return;
      }

      pausePlayback();
      clearPlaybackLayers();
      state.isHistoryMode = true;
      activateSidebarTab('history');

      elBtnLive.classList.remove('hidden');
      elModeBadge.textContent = `Lịch sử (${data.date})`;
      elModeBadge.className =
        'text-[11px] px-2 py-0.5 rounded-full bg-blue-100 text-blue-700 font-medium';

      // Hide all live map layers cleanly to avoid any overlap
      for (const marker of state.markers.values()) {
        if (map.hasLayer(marker)) map.removeLayer(marker);
      }
      if (map.hasLayer(state.liveTrailLayerGroup)) map.removeLayer(state.liveTrailLayerGroup);
      if (map.hasLayer(state.liveWaypointLayerGroup)) map.removeLayer(state.liveWaypointLayerGroup);

      const points = data.points || [];
      state.historyPoints = points;

      document.getElementById('history-summary-title').textContent =
        `Xe #${data.vehicle_id} - Ngày ${data.date}`;
      document.getElementById('history-points').textContent = String(data.point_count);
      document.getElementById('history-total-packets').textContent = `${data.total_packets_day ?? data.point_count} gói`;
      document.getElementById('history-distance').textContent =
        `${Number(data.total_distance_km || 0).toFixed(3)} km`;
      document.getElementById('history-speed-stats').textContent =
        `${Number(data.avg_speed_kmh || 0).toFixed(1)} / ${Number(data.max_speed_kmh || 0).toFixed(1)} km/h`;
      elHistorySummary.classList.remove('hidden');

      if (points.length === 0) {
        elPlaybackControls.classList.add('hidden');
        alert('Không có tọa độ GPS hợp lệ trong ngày đã chọn.');
        return;
      }

      // Draw faint full-day background reference track + Start/End markers
      const allLatLngs = points.map((p) => [p.lat, p.lng]);
      const bgTrack = L.polyline(allLatLngs, {
        color: '#94a3b8',
        weight: 3,
        opacity: 0.45,
      });
      state.historyBaseLayer.addLayer(bgTrack);

      const first = points[0];
      const last = points[points.length - 1];
      const startMarker = L.circleMarker([first.lat, first.lng], {
        radius: 6,
        color: '#ffffff',
        weight: 2,
        fillColor: '#16a34a',
        fillOpacity: 1,
      }).bindPopup(`Bắt đầu: ${escapeHtml(first.received_at_vn)}`);
      const endMarker = L.circleMarker([last.lat, last.lng], {
        radius: 6,
        color: '#ffffff',
        weight: 2,
        fillColor: '#dc2626',
        fillOpacity: 1,
      }).bindPopup(`Kết thúc: ${escapeHtml(last.received_at_vn)}`);
      state.historyBaseLayer.addLayer(startMarker);
      state.historyBaseLayer.addLayer(endMarker);

      elPbSlider.min = '0';
      elPbSlider.max = String(points.length - 1);
      document.getElementById('pb-start-time').textContent = formatVnHms(first);
      document.getElementById('pb-end-time').textContent = formatVnHms(last);
      elPlaybackControls.classList.remove('hidden');

      // Show full trail initially at end point; user can hit Play (restarts at 0) or scrub slider
      renderPlaybackAtIndex(points.length - 1, false);
      fitActiveBounds();
    } catch (err) {
      console.error('Lỗi tra cứu lịch sử:', err);
      alert('Không thể kết nối máy chủ để tải lịch sử.');
    }
  }

  // ---------------- WebSocket Handling ----------------

  function setWsBadge(connected, text) {
    if (connected) {
      elWsStatus.className =
        'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-medium bg-emerald-500/20 text-emerald-200 border border-emerald-400/30';
      elWsStatus.innerHTML = `<span class="w-2 h-2 rounded-full bg-emerald-400"></span><span>${escapeHtml(text)}</span>`;
    } else {
      elWsStatus.className =
        'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-medium bg-amber-500/20 text-amber-200 border border-amber-400/30';
      elWsStatus.innerHTML = `<span class="w-2 h-2 rounded-full bg-amber-400 animate-pulse"></span><span>${escapeHtml(text)}</span>`;
    }
  }

  function handleWsMessage(msg) {
    if (!msg || !msg.type) return;

    if (msg.type === 'gateway_config' && msg.config) {
      renderGateway(msg.config);
      return;
    }

    if (msg.type === 'vehicle_status' && msg.vehicle) {
      state.vehicles.set(msg.vehicle.vehicle_id, msg.vehicle);
      updateVehicleMarker(msg.vehicle, false);
      renderVehicleList();
      return;
    }

    if (msg.type === 'telemetry' && msg.vehicle) {
      const v = msg.vehicle;
      const currentVnDate = getTodayVnDate();
      if (currentVnDate !== state.todayVnDate) {
        state.todayVnDate = currentVnDate;
        state.dailyPoints.clear();
        rebuildAllLiveTrails();
      }

      if (v.last_seen_at) {
        const srvSeen = Date.parse(v.last_seen_at);
        if (Number.isFinite(srvSeen)) {
          state.serverClockOffsetMs = srvSeen - Date.now();
        }
      }

      state.vehicles.set(v.vehicle_id, v);
      if (msg.log && msg.log.gps_fix === 1) {
        appendLiveTrailPoint(v.vehicle_id, msg.log);
      }
      updateVehicleMarker(v, true);
      renderVehicleList();
    }
  }

  function connectWebSocket() {
    if (state.wsReconnectTimer) {
      clearTimeout(state.wsReconnectTimer);
      state.wsReconnectTimer = null;
    }

    const wsProto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(`${wsProto}//${location.host}/ws`);
    state.ws = ws;

    ws.addEventListener('open', () => {
      setWsBadge(true, 'Trực tuyến (WS)');
      if (state.wsPingTimer) clearInterval(state.wsPingTimer);
      state.wsPingTimer = setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) {
          ws.send('ping');
        }
      }, 25000);
    });

    ws.addEventListener('message', (event) => {
      try {
        const data = JSON.parse(event.data);
        handleWsMessage(data);
      } catch (err) {
        console.error('Dữ liệu WebSocket không hợp lệ:', err);
      }
    });

    ws.addEventListener('close', () => {
      if (state.wsPingTimer) {
        clearInterval(state.wsPingTimer);
        state.wsPingTimer = null;
      }
      setWsBadge(false, 'Mất kết nối, thử lại...');
      state.wsReconnectTimer = setTimeout(connectWebSocket, 3000);
    });

    ws.addEventListener('error', () => {
      ws.close();
    });
  }

  // ---------------- Event Listeners ----------------

  elBtnToggleSidebar.addEventListener('click', openMobileSidebar);
  elBtnCloseSidebar.addEventListener('click', closeMobileSidebar);
  elSidebarBackdrop.addEventListener('click', closeMobileSidebar);

  elBtnTabLive.addEventListener('click', () => {
    if (state.isHistoryMode) {
      exitHistoryMode();
    } else {
      activateSidebarTab('live');
    }
  });
  elBtnTabHistory.addEventListener('click', () => activateSidebarTab('history'));

  elBtnColorSpeed.addEventListener('click', () => {
    state.colorMode = 'speed';
    updateToolbarButtons();
    if (state.isHistoryMode) {
      renderPlaybackAtIndex(state.playbackIndex, false);
    } else {
      rebuildAllLiveTrails();
    }
  });

  elBtnColorRssi.addEventListener('click', () => {
    state.colorMode = 'rssi';
    updateToolbarButtons();
    if (state.isHistoryMode) {
      renderPlaybackAtIndex(state.playbackIndex, false);
    } else {
      rebuildAllLiveTrails();
    }
  });

  elBtnToggleWaypoints.addEventListener('click', () => {
    state.showWaypoints = !state.showWaypoints;
    updateToolbarButtons();
    if (state.isHistoryMode) {
      if (state.showWaypoints && !map.hasLayer(state.historyWaypointLayer)) {
        state.historyWaypointLayer.addTo(map);
      } else if (!state.showWaypoints && map.hasLayer(state.historyWaypointLayer)) {
        map.removeLayer(state.historyWaypointLayer);
      }
    } else {
      if (state.showWaypoints && !map.hasLayer(state.liveWaypointLayerGroup)) {
        state.liveWaypointLayerGroup.addTo(map);
      } else if (!state.showWaypoints && map.hasLayer(state.liveWaypointLayerGroup)) {
        map.removeLayer(state.liveWaypointLayerGroup);
      }
    }
  });

  elBtnToggleFollow.addEventListener('click', () => {
    state.autoFollow = !state.autoFollow;
    updateToolbarButtons();
  });

  elBtnFitBounds.addEventListener('click', fitActiveBounds);

  elBtnHistory.addEventListener('click', loadHistoryRoute);
  elBtnLive.addEventListener('click', exitHistoryMode);

  elBtnPbPlay.addEventListener('click', togglePlayback);
  elBtnPbReset.addEventListener('click', () => {
    pausePlayback();
    renderPlaybackAtIndex(0, false);
  });

  elPbSlider.addEventListener('input', (event) => {
    pausePlayback();
    const targetIdx = parseInt(event.target.value, 10);
    renderPlaybackAtIndex(targetIdx, false);
  });

  document.querySelectorAll('.pb-speed-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.playbackSpeed = parseInt(btn.getAttribute('data-pb-speed') || '1', 10);
      document.querySelectorAll('.pb-speed-btn').forEach((other) => {
        const active = other === btn;
        other.className = active
          ? 'pb-speed-btn px-2 py-1 rounded text-[11px] font-semibold bg-blue-600 text-white'
          : 'pb-speed-btn px-2 py-1 rounded text-[11px] font-semibold bg-slate-200 text-slate-700';
      });
    });
  });

  // 1-second tick for Black-Box HUD elapsed counter
  setInterval(renderLiveHud, 1000);

  (async function init() {
    updateToolbarButtons();
    await loadGatewayConfig();
    await loadInitialVehicles();
    connectWebSocket();
  })();
})();
