/* Orbis Client Runtime (v0.2) — Studio Telemetry HUD, Auto-Sleep Disconnect Guard & Ambient Sensor Readout */

(function () {
  const MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December"
  ];
  const DAYS_SHORT = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"];
  const OFFLINE_SLEEP_MS = 20000;

  let lastRenderedDayKey = "";
  let ws = null;
  let reconnectTimer = null;
  let offlineSleepTimer = null;
  let isDeckMode = false;
  let clientTier = "wired";
  let canControlMonitor = true;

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
      `${DAYS_SHORT[now.getDay()]} · ${MONTHS[now.getMonth()].slice(0, 3).toUpperCase()} ${pad2(now.getDate())} · ${now.getFullYear()}`;

    const dayKey = `${now.getFullYear()}-${now.getMonth()}-${now.getDate()}`;
    if (dayKey !== lastRenderedDayKey) {
      lastRenderedDayKey = dayKey;
      renderCalendar(now.getFullYear(), now.getMonth());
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

  function updateNativeSensorStatus() {
    const luxEl = document.getElementById("lux-status");
    if (!luxEl || !window.OrbisNative) return;
    try {
      const lux = window.OrbisNative.getAmbientLux?.();
      const brt = window.OrbisNative.getBrightness?.();
      const brtPct = brt != null ? Math.round(brt * 100) : "--";
      if (lux != null && lux >= 0) {
        luxEl.textContent = `LUX ${Math.round(lux)} · BRT ${brtPct}%`;
      } else {
        luxEl.textContent = `BRT ${brtPct}%`;
      }
    } catch (_) {}
  }

  function applyTelemetry(data) {
    if (!data || data.type !== "telemetry") return;

    const mac = data.mac || {};
    const ram = mac.ram || {};
    const net = mac.net || {};
    const media = data.media || {};
    const phone = data.phone || {};

    const cpuPct = mac.cpu_pct != null ? Number(mac.cpu_pct) : 0;
    document.getElementById("stat-cpu").textContent = `${cpuPct.toFixed(1)}%`;
    const cpuBar = document.getElementById("bar-cpu");
    cpuBar.style.width = `${Math.min(100, Math.max(0, cpuPct))}%`;
    cpuBar.classList.toggle("high", cpuPct >= 80);

    const ramPct = ram.pct != null ? Number(ram.pct) : 0;
    document.getElementById("stat-ram").textContent =
      ram.used_gb != null ? `${ram.used_gb}/${ram.total_gb} GB (${Math.round(ramPct)}%)` : "-- / -- GB";
    const ramBar = document.getElementById("bar-ram");
    ramBar.style.width = `${Math.min(100, Math.max(0, ramPct))}%`;
    ramBar.classList.toggle("high", ramPct >= 85);

    document.getElementById("stat-net").textContent =
      `↓${formatRate(net.down_kbps || 0)} ↑${formatRate(net.up_kbps || 0)}`;
    document.getElementById("stat-app").textContent = mac.active_app || "--";

    const dot = document.getElementById("media-dot");
    const mediaText = document.getElementById("media-text");
    if (media.title) {
      mediaText.textContent = media.artist ? `${media.title} — ${media.artist}` : media.title;
      dot.classList.toggle("playing", media.state === "playing");
    } else {
      mediaText.textContent = "MEDIA STANDBY";
      dot.classList.remove("playing");
    }

    const camoEl = document.getElementById("camo-status");
    if (mac.webcam_active || mac.camo_active) {
      camoEl.textContent = "CAM ACTIVE";
      camoEl.className = "text-ok";
    } else {
      camoEl.textContent = "CAM READY";
      camoEl.className = "";
    }

    const phoneEl = document.getElementById("phone-status");
    const batDot = document.getElementById("bat-dot");
    if (phone.connected && phone.capacity != null) {
      const curr = phone.current_ma != null ? ` · ${phone.current_ma} mA` : "";
      const temp = phone.temp_c != null ? ` · ${phone.temp_c}°C` : "";
      phoneEl.textContent = `BAT ${phone.capacity}% ${phone.mode}${curr}${temp}`;
      const isWarm = phone.temp_c != null && phone.temp_c >= 38.0;
      batDot.classList.toggle("dot-warn", isWarm);
      batDot.classList.toggle("dot-ok", !isWarm);
      phoneEl.classList.toggle("text-warn", isWarm);
    } else {
      phoneEl.textContent = "BAT --%";
    }

    if (clientTier === "lan" && typeof mac.awake === "boolean") {
      window.OrbisNative?.setKeepScreenOn?.(mac.awake);
    }

    if (isDeckMode) {
      if (canControlMonitor) {
        applyMonitorState(data.monitor);
      }
      updateDeckBatteryHint();
    }
  }

  function applyMonitorState(mon) {
    const readout = document.getElementById("mon-readout");
    const deck = document.getElementById("deck-controls");
    if (!readout || !deck) return;

    if (!mon || !mon.available) {
      readout.textContent = "NO DDC DISPLAY";
      deck.querySelectorAll("[data-input]").forEach((b) => b.classList.remove("active"));
      return;
    }
    const parts = [];
    if (mon.input) parts.push(mon.input);
    if (mon.brightness != null) parts.push(`BRT ${mon.brightness}%`);
    if (mon.volume != null) parts.push(mon.muted ? "MUTED" : `VOL ${mon.volume}`);
    readout.textContent = parts.join(" · ") || "ONLINE";

    deck.querySelectorAll("[data-input]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.input === mon.input);
    });
  }

  function updateDeckBatteryHint() {
    const hint = document.getElementById("deck-bat-hint");
    if (!hint || !navigator.getBattery) return;
    navigator.getBattery().then((bat) => {
      const pct = Math.round(bat.level * 100);
      if (bat.charging && pct >= 70) {
        hint.textContent = `DECK BATTERY ${pct}% — UNPLUG TO PROTECT CELL`;
        hint.classList.remove("hidden");
      } else if (!bat.charging && pct <= 35) {
        hint.textContent = `DECK BATTERY ${pct}% — PLUG IN TO CHARGE`;
        hint.classList.remove("hidden");
      } else {
        hint.classList.add("hidden");
      }
    }).catch(() => {});
  }

  function handleActionAck(ack) {
    const el = document.getElementById("deck-ack");
    if (!el || !ack) return;
    const label = String(ack.action || "").replace(/^monitor_/, "").toUpperCase();
    const detail = ack.detail === "rate_limited" ? "RATE LIMITED" : (ack.detail || label);
    el.textContent = ack.ok ? `OK · ${detail}` : `ERR · ${detail}`;
  }

  function setWsStatus(text, ok) {
    const el = document.getElementById("ws-status");
    el.textContent = text;
    el.className = ok ? "text-ok" : "";
  }

  function applyCapabilities(msg) {
    clientTier = msg.tier || "wired";
    canControlMonitor = Boolean(msg.capabilities?.monitor_ddc);
    setWsStatus(clientTier === "lan" ? "WIFI LIVE" : "USB LIVE", true);

    const deck = document.getElementById("deck-controls");
    if (!deck) return;
    if (!canControlMonitor) {
      deck.querySelectorAll(".deck-section").forEach((sec) => {
        if (sec.querySelector('[data-action^="monitor_"]') && !sec.querySelector('[data-action^="media_"]')) {
          sec.classList.add("hidden");
        }
      });
      deck.querySelectorAll('[data-action^="monitor_"], [data-action="sleep_display"]').forEach((btn) => {
        btn.classList.add("hidden");
      });
    }
  }

  function onConnected() {
    if (offlineSleepTimer) {
      clearTimeout(offlineSleepTimer);
      offlineSleepTimer = null;
    }
    window.OrbisNative?.setKeepScreenOn?.(true);
    setWsStatus(clientTier === "lan" ? "WIFI LIVE" : "USB LIVE", true);
  }

  function onDisconnected() {
    setWsStatus("MAC OFFLINE", false);
    if (!offlineSleepTimer) {
      // If Mac shuts down or cable unplugs for >20s, let the AMOLED screen sleep naturally
      offlineSleepTimer = setTimeout(() => {
        window.OrbisNative?.setKeepScreenOn?.(false);
      }, OFFLINE_SLEEP_MS);
    }
  }

  function connectWS() {
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const token = new URLSearchParams(location.search).get("token");
    const wsQuery = token ? `?token=${encodeURIComponent(token)}` : "";
    const url = `${proto}//${location.host}/ws${wsQuery}`;
    setWsStatus(token || clientTier === "lan" ? "WIFI SYNC..." : "USB SYNC...", false);

    try {
      ws = new WebSocket(url);
    } catch (_) {
      onDisconnected();
      scheduleReconnect();
      return;
    }

    ws.onopen = () => onConnected();
    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === "hello") applyCapabilities(msg);
        else if (msg.type === "telemetry") applyTelemetry(msg);
        else if (msg.type === "ack") handleActionAck(msg);
      } catch (_) {}
    };
    ws.onclose = () => {
      onDisconnected();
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

  function initOptionalDeckMode() {
    const params = new URLSearchParams(location.search);
    if (params.get("mode") !== "deck") return;
    isDeckMode = true;
    const cal = document.getElementById("hud-calendar");
    const deck = document.getElementById("deck-controls");
    if (cal) cal.classList.add("hidden");
    if (!deck) return;
    deck.classList.remove("hidden");
    deck.querySelectorAll(".ctrl-btn[data-action]").forEach((btn) => {
      const confirmLabel = btn.dataset.confirm;
      const baseLabel = btn.textContent.trim();
      let confirmTimer = null;

      btn.addEventListener("click", () => {
        if (confirmLabel && !btn.classList.contains("armed")) {
          btn.classList.add("armed");
          btn.textContent = confirmLabel;
          const ackEl = document.getElementById("deck-ack");
          if (ackEl) ackEl.textContent = "TAP AGAIN TO CONFIRM (3S)";
          if (confirmTimer) clearTimeout(confirmTimer);
          confirmTimer = setTimeout(() => {
            btn.classList.remove("armed");
            btn.textContent = baseLabel;
            if (ackEl && ackEl.textContent === "TAP AGAIN TO CONFIRM (3S)") {
              ackEl.textContent = "READY";
            }
            confirmTimer = null;
          }, 3500);
          return;
        }

        if (confirmTimer) {
          clearTimeout(confirmTimer);
          confirmTimer = null;
        }
        if (confirmLabel) {
          btn.classList.remove("armed");
          btn.textContent = baseLabel;
        }
        btn.classList.add("flash");
        setTimeout(() => btn.classList.remove("flash"), 180);
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: "action", action: btn.dataset.action }));
        }
      });
    });
    updateDeckBatteryHint();
  }

  document.addEventListener("DOMContentLoaded", () => {
    window.OrbisBurnIn?.init();
    initOptionalDeckMode();
    updateClock();
    updateNativeSensorStatus();
    setInterval(updateClock, 1000);
    setInterval(updateNativeSensorStatus, 2500);
    connectWS();
  });
})();
