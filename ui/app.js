/* Orbis Client Runtime — Clock, Normal Month Calendar, Live USB WebSocket & Touch Controls */

(function () {
  const MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December"
  ];
  const DAYS_SHORT = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

  let calYear = new Date().getFullYear();
  let calMonth = new Date().getMonth();
  let lastRenderedDayKey = "";
  let ws = null;
  let reconnectTimer = null;

  function pad2(n) {
    return String(n).padStart(2, "0");
  }

  function formatRate(kbps) {
    if (kbps >= 1024) {
      return `${(kbps / 1024).toFixed(1)}M`;
    }
    return `${Math.round(kbps)}K`;
  }

  function updateClock() {
    const now = new Date();
    const h24 = now.getHours();
    const h12 = h24 % 12 || 12;
    const ampm = h24 >= 12 ? "PM" : "AM";

    document.getElementById("clock-hm").textContent = `${pad2(h12)}:${pad2(now.getMinutes())}`;
    document.getElementById("clock-ampm").textContent = ampm;
    document.getElementById("clock-date").textContent =
      `${DAYS_SHORT[now.getDay()]}, ${MONTHS[now.getMonth()].slice(0, 3)} ${now.getDate()}, ${now.getFullYear()}`;

    const dayKey = `${now.getFullYear()}-${now.getMonth()}-${now.getDate()}`;
    if (dayKey !== lastRenderedDayKey) {
      calYear = now.getFullYear();
      calMonth = now.getMonth();
      lastRenderedDayKey = dayKey;
      renderCalendar(calYear, calMonth);
    }
  }

  function renderCalendar(year, month) {
    const titleEl = document.getElementById("cal-title");
    const daysEl = document.getElementById("cal-days");
    titleEl.textContent = `${MONTHS[month]} ${year}`;
    daysEl.innerHTML = "";

    const today = new Date();
    const isCurrentMonth = today.getFullYear() === year && today.getMonth() === month;
    const firstDow = new Date(year, month, 1).getDay();
    const daysInMonth = new Date(year, month + 1, 0).getDate();
    const prevMonthDays = new Date(year, month, 0).getDate();

    const totalCells = firstDow + daysInMonth > 35 ? 42 : 35;
    for (let i = 0; i < totalCells; i++) {
      const cell = document.createElement("div");
      cell.className = "cal-day";
      if (i < firstDow) {
        cell.textContent = String(prevMonthDays - firstDow + i + 1);
      } else if (i < firstDow + daysInMonth) {
        const d = i - firstDow + 1;
        cell.textContent = String(d);
        cell.classList.add("in-month");
        if (isCurrentMonth && d === today.getDate()) {
          cell.classList.add("today");
        }
      } else {
        cell.textContent = String(i - (firstDow + daysInMonth) + 1);
      }
      daysEl.appendChild(cell);
    }
  }

  function applyTelemetry(data) {
    if (!data || data.type !== "telemetry") return;

    const mac = data.mac || {};
    const ram = mac.ram || {};
    const net = mac.net || {};
    const media = data.media || {};
    const phone = data.phone || {};

    document.getElementById("stat-cpu").textContent =
      mac.cpu_pct != null ? `${mac.cpu_pct}%` : "--%";
    document.getElementById("stat-ram").textContent =
      ram.used_gb != null ? `${ram.used_gb}/${ram.total_gb}G` : "-- GB";
    document.getElementById("stat-net").textContent =
      `↓${formatRate(net.down_kbps || 0)} ↑${formatRate(net.up_kbps || 0)}`;
    document.getElementById("stat-app").textContent = mac.active_app || "--";

    const dot = document.getElementById("media-dot");
    const mediaText = document.getElementById("media-text");
    if (media.title) {
      mediaText.textContent = media.artist ? `${media.title} — ${media.artist}` : media.title;
      dot.classList.toggle("playing", media.state === "playing");
    } else {
      mediaText.textContent = "No active media";
      dot.classList.remove("playing");
    }

    const phoneEl = document.getElementById("phone-status");
    if (phone.connected && phone.capacity != null) {
      const curr = phone.current_ma != null ? ` · ${phone.current_ma} mA` : "";
      const temp = phone.temp_c != null ? ` · ${phone.temp_c}°C` : "";
      phoneEl.textContent = `BAT ${phone.capacity}% ${phone.mode}${curr}${temp}`;
    } else {
      phoneEl.textContent = "BAT --%";
    }
  }

  function setWsStatus(text) {
    document.getElementById("ws-status").textContent = text;
  }

  function connectWS() {
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${location.host}/ws`;
    setWsStatus("USB CONNECTING");

    try {
      ws = new WebSocket(url);
    } catch (_) {
      scheduleReconnect();
      return;
    }

    ws.onopen = () => setWsStatus("USB LIVE");
    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === "telemetry") applyTelemetry(msg);
      } catch (_) {}
    };
    ws.onclose = () => {
      setWsStatus("USB RECONNECTING");
      scheduleReconnect();
    };
    ws.onerror = () => {
      try { ws.close(); } catch (_) {}
    };
  }

  function scheduleReconnect() {
    if (!reconnectTimer) {
      reconnectTimer = setTimeout(connectWS, 3000);
    }
  }

  function sendAction(action, btn) {
    if (btn) {
      btn.classList.add("flash");
      setTimeout(() => btn.classList.remove("flash"), 180);
    }
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "action", action }));
    }
  }

  function initControls() {
    document.getElementById("cal-prev").addEventListener("click", () => {
      calMonth -= 1;
      if (calMonth < 0) { calMonth = 11; calYear -= 1; }
      renderCalendar(calYear, calMonth);
    });

    document.getElementById("cal-next").addEventListener("click", () => {
      calMonth += 1;
      if (calMonth > 11) { calMonth = 0; calYear += 1; }
      renderCalendar(calYear, calMonth);
    });

    document.getElementById("cal-title").addEventListener("click", () => {
      const now = new Date();
      calYear = now.getFullYear();
      calMonth = now.getMonth();
      renderCalendar(calYear, calMonth);
    });

    document.querySelectorAll(".ctrl-btn[data-action]").forEach((btn) => {
      btn.addEventListener("click", () => sendAction(btn.dataset.action, btn));
    });

    const fsBtn = document.getElementById("btn-fullscreen");
    if (window.OrbisNative?.isNativeApp?.()) {
      fsBtn.style.display = "none";
      if (fsBtn.previousElementSibling?.classList.contains("sep")) {
        fsBtn.previousElementSibling.style.display = "none";
      }
    } else {
      fsBtn.addEventListener("click", () => {
        if (!document.fullscreenElement) {
          document.documentElement.requestFullscreen?.().catch(() => {});
        } else {
          document.exitFullscreen?.().catch(() => {});
        }
      });
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    window.OrbisBurnIn?.init();
    initControls();
    updateClock();
    setInterval(updateClock, 1000);
    connectWS();
  });
})();
