(() => {
  const STORAGE_KEY = 'lora_admin_password';

  const elLoginSection = document.getElementById('login-section');
  const elDashboardSection = document.getElementById('dashboard-section');
  const elLoginForm = document.getElementById('login-form');
  const elPasswordInput = document.getElementById('admin-password');
  const elLoginError = document.getElementById('login-error');
  const elBtnLogout = document.getElementById('btn-logout');

  const elFilterSession = document.getElementById('filter-session');
  const elBtnToggleAddSession = document.getElementById('btn-toggle-add-session');
  const elBtnActivateSession = document.getElementById('btn-activate-session');
  const elBtnDeleteSession = document.getElementById('btn-delete-session');
  const elAddSessionForm = document.getElementById('add-session-form');
  const elNewSessionTag = document.getElementById('new-session-tag');
  const elNewSessionSf = document.getElementById('new-session-sf');
  const elNewSessionActivate = document.getElementById('new-session-activate');
  const elBtnCancelAddSession = document.getElementById('btn-cancel-add-session');
  const elSessionFeedback = document.getElementById('session-feedback');

  const elFilterVehicle = document.getElementById('filter-vehicle');
  const elFilterLogDate = document.getElementById('filter-log-date');
  const elBtnClearLogDate = document.getElementById('btn-clear-log-date');
  const elAutoRefresh = document.getElementById('auto-refresh');
  const elBtnRefresh = document.getElementById('btn-refresh');
  const elBtnExport = document.getElementById('btn-export-csv');

  const elSummaryBody = document.getElementById('summary-tbody');
  const elLogsBody = document.getElementById('logs-tbody');
  const elLogsCount = document.getElementById('logs-count');

  let rssiSnrChart = null;
  let rssiDistChart = null;
  let refreshTimer = null;
  let currentActiveSession = '';
  let pendingSessionSelect = null;

  function escapeHtml(raw) {
    return String(raw ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function getPassword() {
    return sessionStorage.getItem(STORAGE_KEY) || '';
  }

  function showLogin(message = '') {
    sessionStorage.removeItem(STORAGE_KEY);
    if (refreshTimer) {
      clearInterval(refreshTimer);
      refreshTimer = null;
    }
    elDashboardSection.classList.add('hidden');
    elBtnLogout.classList.add('hidden');
    elLoginSection.classList.remove('hidden');
    if (message) {
      elLoginError.textContent = message;
      elLoginError.classList.remove('hidden');
    } else {
      elLoginError.classList.add('hidden');
    }
  }

  function showDashboard() {
    elLoginSection.classList.add('hidden');
    elLoginError.classList.add('hidden');
    elDashboardSection.classList.remove('hidden');
    elBtnLogout.classList.remove('hidden');
    startAutoRefresh();
  }

  async function adminFetch(url, options = {}) {
    const pwd = getPassword();
    const headers = new Headers(options.headers || {});
    headers.set('X-Admin-Password', pwd);

    const res = await fetch(url, { ...options, headers });
    if (res.status === 401) {
      showLogin('Phiên đăng nhập hết hạn hoặc sai mật khẩu.');
      throw new Error('Unauthorized');
    }
    return res;
  }

  async function attemptLogin(password) {
    const res = await fetch('/api/admin/login', {
      method: 'POST',
      headers: { 'X-Admin-Password': password },
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || 'Mật khẩu quản trị không đúng.');
    }
    sessionStorage.setItem(STORAGE_KEY, password);
    showDashboard();
    await refreshAnalytics();
  }

  function showSessionFeedback(message, isError = false) {
    if (!message) {
      elSessionFeedback.classList.add('hidden');
      return;
    }
    elSessionFeedback.textContent = message;
    elSessionFeedback.className = isError
      ? 'text-xs rounded-lg px-3 py-2 bg-rose-50 text-rose-700 border border-rose-200'
      : 'text-xs rounded-lg px-3 py-2 bg-emerald-50 text-emerald-700 border border-emerald-200';
    elSessionFeedback.classList.remove('hidden');
  }

  function syncSessionActionButtons() {
    const selected = elFilterSession.value.trim();
    if (selected) {
      elBtnDeleteSession.classList.remove('hidden');
      if (currentActiveSession && selected !== currentActiveSession) {
        elBtnActivateSession.classList.remove('hidden');
      } else {
        elBtnActivateSession.classList.add('hidden');
      }
    } else {
      elBtnDeleteSession.classList.add('hidden');
      elBtnActivateSession.classList.add('hidden');
    }
  }

  function updateSessionOptions(sessions, activeSession) {
    currentActiveSession = activeSession || '';
    const desired = pendingSessionSelect !== null ? pendingSessionSelect : elFilterSession.value;
    pendingSessionSelect = null;

    elFilterSession.innerHTML = '<option value="">Tất cả phiên đo</option>';
    for (const tag of sessions || []) {
      const opt = document.createElement('option');
      opt.value = tag;
      opt.textContent = tag === activeSession ? `${tag} (Đang chạy)` : tag;
      elFilterSession.appendChild(opt);
    }
    if (desired && (sessions || []).includes(desired)) {
      elFilterSession.value = desired;
    }
    syncSessionActionButtons();
  }

  async function createSession(event) {
    event.preventDefault();
    const tag = elNewSessionTag.value.trim();
    const sf = parseInt(elNewSessionSf.value, 10);
    const activate = elNewSessionActivate.checked;
    if (!tag) return;

    try {
      const res = await adminFetch('/api/admin/sessions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_tag: tag, sf, activate }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showSessionFeedback(data.detail || 'Không thể tạo phiên đo.', true);
        return;
      }
      elNewSessionTag.value = '';
      elAddSessionForm.classList.add('hidden');
      pendingSessionSelect = data.session_tag;
      showSessionFeedback(
        activate
          ? `Đã tạo và kích hoạt phiên '${data.session_tag}' (SF${data.sf}).`
          : `Đã tạo phiên '${data.session_tag}' (SF${data.sf}).`
      );
      await refreshAnalytics();
    } catch (err) {
      if (err.message !== 'Unauthorized') {
        showSessionFeedback('Lỗi kết nối khi tạo phiên đo.', true);
      }
    }
  }

  async function activateSelectedSession() {
    const tag = elFilterSession.value.trim();
    if (!tag) return;
    try {
      const res = await adminFetch(`/api/admin/sessions/${encodeURIComponent(tag)}/activate`, {
        method: 'PUT',
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showSessionFeedback(data.detail || 'Không thể kích hoạt phiên đo.', true);
        return;
      }
      showSessionFeedback(`Đã chuyển phiên đang đo sang '${data.active_session_tag}' (SF${data.sf}).`);
      await refreshAnalytics();
    } catch (err) {
      if (err.message !== 'Unauthorized') {
        showSessionFeedback('Lỗi kết nối khi kích hoạt phiên.', true);
      }
    }
  }

  async function deleteSelectedSession() {
    const tag = elFilterSession.value.trim();
    if (!tag) return;
    const confirmed = window.confirm(
      `Bạn có chắc muốn xoá phiên '${tag}' và toàn bộ gói tin đã lưu trong phiên này không? Thao tác này không thể hoàn tác.`
    );
    if (!confirmed) return;

    try {
      const res = await adminFetch(`/api/admin/sessions/${encodeURIComponent(tag)}`, {
        method: 'DELETE',
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showSessionFeedback(data.detail || 'Không thể xoá phiên đo.', true);
        return;
      }
      elFilterSession.value = '';
      pendingSessionSelect = '';
      showSessionFeedback(
        `Đã xoá phiên '${data.deleted_session}' (${data.deleted_logs} gói tin). Phiên hiện tại: '${data.active_session_tag}'.`
      );
      await refreshAnalytics();
    } catch (err) {
      if (err.message !== 'Unauthorized') {
        showSessionFeedback('Lỗi kết nối khi xoá phiên đo.', true);
      }
    }
  }

  function renderSummary(data) {
    updateSessionOptions(data.available_sessions, data.active_session_tag);

    const totals = data.totals || {};
    document.getElementById('kpi-nodes').textContent = String(totals.node_count ?? 0);
    document.getElementById('kpi-received').textContent = String(totals.received_packets ?? 0);
    document.getElementById('kpi-lost').textContent = String(totals.lost_packets ?? 0);
    document.getElementById('kpi-plr').textContent = `${Number(totals.plr_percent ?? 0).toFixed(2)}%`;

    const nodes = data.nodes || [];
    if (nodes.length === 0) {
      elSummaryBody.innerHTML =
        '<tr><td colspan="7" class="py-6 text-center text-slate-400">Chưa có dữ liệu cho phiên đo này.</td></tr>';
      return;
    }

    elSummaryBody.innerHTML = nodes
      .map((n) => {
        const rssiRange = `${n.rssi_min ?? '--'} / ${n.rssi_avg ?? '--'} / ${n.rssi_max ?? '--'}`;
        return `
          <tr class="hover:bg-slate-50">
            <td class="py-2.5 pr-3 font-semibold text-slate-900">#${escapeHtml(n.vehicle_id)}</td>
            <td class="py-2.5 px-2 text-emerald-700 font-medium">${escapeHtml(n.received_packets)}</td>
            <td class="py-2.5 px-2 text-amber-700 font-medium">${escapeHtml(n.lost_packets)}</td>
            <td class="py-2.5 px-2 font-semibold ${n.plr_percent > 5 ? 'text-rose-600' : 'text-slate-700'}">
              ${Number(n.plr_percent || 0).toFixed(2)}%
            </td>
            <td class="py-2.5 px-2 font-mono text-xs">${escapeHtml(rssiRange)} dBm</td>
            <td class="py-2.5 px-2 font-mono text-xs">${n.snr_avg ?? '--'} dB</td>
            <td class="py-2.5 pl-2 font-mono text-xs">${n.max_distance_to_gw_m ?? '--'} m</td>
          </tr>
        `;
      })
      .join('');
  }

  function renderLogsAndCharts(logs) {
    elLogsCount.textContent = `${logs.length} bản ghi`;

    if (logs.length === 0) {
      elLogsBody.innerHTML =
        '<tr><td colspan="11" class="py-6 text-center text-slate-400">Không có gói tin nào phù hợp bộ lọc.</td></tr>';
    } else {
      elLogsBody.innerHTML = logs
        .map((r) => {
          const gpsBadge =
            r.gps_fix === 1
              ? '<span class="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700">OK</span>'
              : '<span class="px-1.5 py-0.5 rounded bg-orange-50 text-orange-700">No Fix</span>';
          const coordText =
            r.gps_fix === 1
              ? `${Number(r.lat).toFixed(5)}, ${Number(r.lng).toFixed(5)}`
              : '--';
          const distText =
            r.distance_to_gw_m !== null && r.distance_to_gw_m !== undefined
              ? `${Number(r.distance_to_gw_m).toFixed(1)} m`
              : '--';
          return `
            <tr class="hover:bg-slate-50 font-mono">
              <td class="py-2 pr-2 whitespace-nowrap">${escapeHtml(r.received_at_vn)}</td>
              <td class="py-2 px-2 font-sans">${escapeHtml(r.session_tag)}</td>
              <td class="py-2 px-2 font-semibold">#${escapeHtml(r.vehicle_id)}</td>
              <td class="py-2 px-2">${escapeHtml(r.seq)}</td>
              <td class="py-2 px-2 ${r.lost_packets_before > 0 ? 'text-rose-600 font-bold' : ''}">
                ${escapeHtml(r.lost_packets_before)}
              </td>
              <td class="py-2 px-2 font-sans">${gpsBadge}</td>
              <td class="py-2 px-2">${escapeHtml(coordText)}</td>
              <td class="py-2 px-2">${Number(r.filtered_speed_kmh || 0).toFixed(1)} km/h</td>
              <td class="py-2 px-2">${escapeHtml(distText)}</td>
              <td class="py-2 px-2">${escapeHtml(r.rssi)} dBm</td>
              <td class="py-2 pl-2">${escapeHtml(r.snr)} dB</td>
            </tr>
          `;
        })
        .join('');
    }

    const chronological = [...logs].reverse();
    const labels = chronological.map((r) => {
      const parts = String(r.received_at_vn || '').split(' ');
      return parts[1] || r.received_at_vn || '';
    });
    const rssiValues = chronological.map((r) => r.rssi);
    const snrValues = chronological.map((r) => r.snr);
    const scatterPoints = chronological
      .filter((r) => r.distance_to_gw_m !== null && r.distance_to_gw_m !== undefined)
      .map((r) => ({ x: r.distance_to_gw_m, y: r.rssi }));

    const ctxTime = document.getElementById('chart-rssi-snr').getContext('2d');
    if (rssiSnrChart) {
      rssiSnrChart.data.labels = labels;
      rssiSnrChart.data.datasets[0].data = rssiValues;
      rssiSnrChart.data.datasets[1].data = snrValues;
      rssiSnrChart.update('none');
    } else {
      rssiSnrChart = new Chart(ctxTime, {
        type: 'line',
        data: {
          labels,
          datasets: [
            {
              label: 'RSSI (dBm)',
              data: rssiValues,
              borderColor: '#2563eb',
              backgroundColor: 'rgba(37, 99, 235, 0.15)',
              yAxisID: 'yRssi',
              tension: 0.25,
              pointRadius: 2,
            },
            {
              label: 'SNR (dB)',
              data: snrValues,
              borderColor: '#16a34a',
              backgroundColor: 'rgba(22, 163, 74, 0.15)',
              yAxisID: 'ySnr',
              tension: 0.25,
              pointRadius: 2,
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          interaction: { mode: 'index', intersect: false },
          scales: {
            yRssi: {
              type: 'linear',
              position: 'left',
              title: { display: true, text: 'RSSI (dBm)' },
            },
            ySnr: {
              type: 'linear',
              position: 'right',
              grid: { drawOnChartArea: false },
              title: { display: true, text: 'SNR (dB)' },
            },
          },
        },
      });
    }

    const ctxScatter = document.getElementById('chart-rssi-dist').getContext('2d');
    if (rssiDistChart) {
      rssiDistChart.data.datasets[0].data = scatterPoints;
      rssiDistChart.update('none');
    } else {
      rssiDistChart = new Chart(ctxScatter, {
        type: 'scatter',
        data: {
          datasets: [
            {
              label: 'RSSI theo khoảng cách tới Gateway',
              data: scatterPoints,
              backgroundColor: 'rgba(220, 38, 38, 0.75)',
              pointRadius: 4,
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          scales: {
            x: {
              title: { display: true, text: 'Khoảng cách tới Gateway (m)' },
              beginAtZero: true,
            },
            y: {
              title: { display: true, text: 'RSSI (dBm)' },
            },
          },
        },
      });
    }
  }

  async function refreshAnalytics() {
    try {
      const sessionTag = elFilterSession.value.trim();
      const vehicleId = elFilterVehicle.value.trim();
      const logDate = elFilterLogDate.value.trim();

      if (logDate) {
        elBtnClearLogDate.classList.remove('hidden');
      } else {
        elBtnClearLogDate.classList.add('hidden');
      }

      const summaryParams = new URLSearchParams();
      if (sessionTag) summaryParams.set('session_tag', sessionTag);

      const logParams = new URLSearchParams({ limit: '200' });
      if (sessionTag) logParams.set('session_tag', sessionTag);
      if (vehicleId) logParams.set('vehicle_id', vehicleId);
      if (logDate) logParams.set('date', logDate);

      const [summaryRes, logsRes] = await Promise.all([
        adminFetch(`/api/admin/summary?${summaryParams.toString()}`),
        adminFetch(`/api/admin/logs?${logParams.toString()}`),
      ]);

      if (summaryRes.ok) {
        const summaryData = await summaryRes.json();
        renderSummary(summaryData);
      }
      if (logsRes.ok) {
        const logsData = await logsRes.json();
        renderLogsAndCharts(logsData.logs || []);
      }
    } catch (err) {
      if (err.message !== 'Unauthorized') {
        console.error('Lỗi tải dữ liệu quản trị:', err);
      }
    }
  }

  async function exportCsv() {
    try {
      const sessionTag = elFilterSession.value.trim();
      const logDate = elFilterLogDate.value.trim();
      const params = new URLSearchParams();
      if (sessionTag) params.set('session_tag', sessionTag);
      if (logDate) params.set('date', logDate);
      const query = params.toString();
      const res = await adminFetch(`/api/admin/export.csv${query ? '?' + query : ''}`);
      if (!res.ok) {
        alert('Không thể xuất file CSV.');
        return;
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      const baseTag = sessionTag || 'all_sessions';
      a.download = logDate
        ? `lora_telemetry_${baseTag}_${logDate}.csv`
        : `lora_telemetry_${baseTag}.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      if (err.message !== 'Unauthorized') {
        alert('Lỗi khi tải file CSV.');
      }
    }
  }

  function startAutoRefresh() {
    if (refreshTimer) clearInterval(refreshTimer);
    if (!elAutoRefresh.checked) return;
    refreshTimer = setInterval(refreshAnalytics, 5000);
  }

  elLoginForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    elLoginError.classList.add('hidden');
    try {
      await attemptLogin(elPasswordInput.value);
      elPasswordInput.value = '';
    } catch (err) {
      elLoginError.textContent = err.message;
      elLoginError.classList.remove('hidden');
    }
  });

  elBtnLogout.addEventListener('click', () => showLogin());
  elBtnToggleAddSession.addEventListener('click', () => {
    elAddSessionForm.classList.toggle('hidden');
    if (!elAddSessionForm.classList.contains('hidden')) {
      elNewSessionTag.focus();
    }
  });
  elBtnCancelAddSession.addEventListener('click', () => {
    elAddSessionForm.classList.add('hidden');
    elNewSessionTag.value = '';
  });
  elAddSessionForm.addEventListener('submit', createSession);
  elBtnActivateSession.addEventListener('click', activateSelectedSession);
  elBtnDeleteSession.addEventListener('click', deleteSelectedSession);
  elBtnRefresh.addEventListener('click', refreshAnalytics);
  elFilterSession.addEventListener('change', () => {
    syncSessionActionButtons();
    refreshAnalytics();
  });
  elFilterVehicle.addEventListener('change', refreshAnalytics);
  elFilterLogDate.addEventListener('change', refreshAnalytics);
  elBtnClearLogDate.addEventListener('click', () => {
    elFilterLogDate.value = '';
    refreshAnalytics();
  });
  elAutoRefresh.addEventListener('change', startAutoRefresh);
  elBtnExport.addEventListener('click', exportCsv);

  (async function init() {
    const saved = getPassword();
    if (!saved) {
      showLogin();
      return;
    }
    try {
      await attemptLogin(saved);
    } catch {
      showLogin();
    }
  })();
})();
