/* Orbis Client Runtime (v0.4) — Multi-Page Swipeable HUD + Two-Tier Configurable Deck + Pomodoro */

(function () {
  const MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December"
  ];
  const DAYS_SHORT = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"];
  const OFFLINE_SLEEP_MS = 20000;
  const HUD_IDLE_RETURN_MS = 20000;

  let lastRenderedDayKey = "";
  let ws = null;
  let reconnectTimer = null;
  let offlineSleepTimer = null;
  let hudReturnTimer = null;
  let isDeckMode = false;
  let clientTier = "wired";
  let canControlMonitor = true;
  let canTrackpad = false;
  let currentPageIdx = 0;

  // Shared Pomodoro state
  let pomoSecondsLeft = 25 * 60;
  let pomoMode = "WORK";
  let pomoRunning = false;
  let pomoInterval = null;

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
    if (!titleEl || !daysEl) return;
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
    const focusLuxEl = document.getElementById("focus-lux");
    if (!window.OrbisNative) return;
    try {
      const lux = typeof window.OrbisNative.getAmbientLux === "function" ? window.OrbisNative.getAmbientLux() : null;
      const brt = typeof window.OrbisNative.getBrightness === "function" ? window.OrbisNative.getBrightness() : null;
      const brtPct = brt != null ? Math.round(brt * 100) : "--";
      const compactFooter = isDeckMode || window.innerWidth <= 780;
      const fullText = lux != null && lux >= 0 ? `LUX ${Math.round(lux)} · BRT ${brtPct}%` : `BRT ${brtPct}%`;
      if (luxEl) luxEl.textContent = compactFooter ? `BRT ${brtPct}%` : fullText;
      if (focusLuxEl) focusLuxEl.textContent = fullText;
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
    const activeApp = mac.active_app || "--";
    document.getElementById("stat-app").textContent = activeApp;
    const deckAppNow = document.getElementById("deck-app-now");
    if (deckAppNow) deckAppNow.textContent = `ACTIVE: ${activeApp}`;

    const loadEl = document.getElementById("stat-load");
    if (loadEl && Array.isArray(mac.load_avg) && mac.load_avg.length === 3) {
      loadEl.textContent = mac.load_avg.map((v) => Number(v).toFixed(2)).join(" · ");
    }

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
    if (!isDeckMode && camoEl) {
      if (mac.webcam_active || mac.camo_active) {
        camoEl.textContent = "CAM ACTIVE";
        camoEl.className = "text-ok hud-only";
      } else {
        camoEl.textContent = "CAM READY";
        camoEl.className = "hud-only";
      }
    }

    const phoneEl = document.getElementById("phone-status");
    const focusBatEl = document.getElementById("focus-bat");
    const batDot = document.getElementById("bat-dot");
    if (!isDeckMode) {
      const hudPhone = data.hud_device || data.phone || {};
      if (hudPhone.connected && hudPhone.capacity != null) {
        const curr = hudPhone.current_ma != null ? ` · ${hudPhone.current_ma} mA` : "";
        const temp = hudPhone.temp_c != null ? ` · ${hudPhone.temp_c}°C` : "";
        const summary = `BAT ${hudPhone.capacity}% ${hudPhone.mode}${curr}${temp}`;
        if (phoneEl) {
          phoneEl.textContent = summary;
          const isWarm = hudPhone.temp_c != null && hudPhone.temp_c >= 38.0;
          phoneEl.classList.toggle("text-warn", isWarm);
          if (batDot) {
            batDot.classList.toggle("dot-warn", isWarm);
            batDot.classList.toggle("dot-ok", !isWarm);
          }
        }
        if (focusBatEl) focusBatEl.textContent = `${hudPhone.capacity}% ${hudPhone.mode}${curr}${temp}`;
      } else {
        if (phoneEl) phoneEl.textContent = "BAT --%";
        if (focusBatEl) focusBatEl.textContent = "--";
      }
    }

    if (clientTier === "lan" && typeof mac.awake === "boolean") {
      if (window.OrbisNative && typeof window.OrbisNative.setKeepScreenOn === "function") {
        window.OrbisNative.setKeepScreenOn(mac.awake);
      }
    }

    if (canControlMonitor && !isDeckMode) {
      applyMonitorState(data.monitor);
    }
    if (isDeckMode) {
      updateLocalDeckBattery();
    }
  }

  function applyMonitorState(mon) {
    const readout = document.getElementById("mon-readout");
    const monControls = document.getElementById("monitor-controls");
    if (!readout || !monControls) return;

    if (!mon || !mon.available) {
      readout.textContent = "NO DDC DISPLAY";
      monControls.querySelectorAll("[data-input]").forEach((b) => b.classList.remove("active"));
      return;
    }
    const parts = [];
    if (mon.input) parts.push(mon.input);
    if (mon.brightness != null) parts.push(`BRT ${mon.brightness}%`);
    if (mon.contrast != null) parts.push(`CON ${mon.contrast}%`);
    if (mon.volume != null) parts.push(mon.muted ? "MUTED" : `VOL ${mon.volume}`);
    if (mon.preset) parts.push(mon.preset);
    readout.textContent = parts.join(" · ") || "ONLINE";

    monControls.querySelectorAll("[data-input]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.input === mon.input);
    });
  }

  function renderDeckBatteryState(pct, charging) {
    const phoneEl = document.getElementById("phone-status");
    const batDot = document.getElementById("bat-dot");
    const hint = document.getElementById("deck-bat-hint");
    if (pct == null || pct < 0) {
      if (phoneEl) phoneEl.textContent = "DECK BAT --%";
      return;
    }
    const chgTag = charging ? " CHG" : "";
    if (phoneEl) {
      phoneEl.textContent = `DECK ${pct}%${chgTag}`;
    }
    const warn = (charging && pct >= 80) || (!charging && pct <= 30);
    if (phoneEl) phoneEl.classList.toggle("text-warn", warn);
    if (batDot) {
      batDot.classList.toggle("dot-warn", warn);
      batDot.classList.toggle("dot-ok", !warn);
    }
    if (hint) {
      if (charging && pct >= 75) {
        hint.textContent = `DECK BATTERY ${pct}% — UNPLUG TO PROTECT CELL`;
        hint.classList.remove("hidden");
      } else if (!charging && pct <= 30) {
        hint.textContent = `DECK BATTERY ${pct}% — PLUG IN TO CHARGE`;
        hint.classList.remove("hidden");
      } else {
        hint.classList.add("hidden");
      }
    }
  }

  function updateLocalDeckBattery() {
    if (!isDeckMode) return;
    if (window.OrbisNative && typeof window.OrbisNative.getLocalBatteryPct === "function") {
      try {
        const pct = window.OrbisNative.getLocalBatteryPct();
        const charging = typeof window.OrbisNative.isLocalCharging === "function"
          ? Boolean(window.OrbisNative.isLocalCharging())
          : false;
        if (pct >= 0) {
          renderDeckBatteryState(pct, charging);
          return;
        }
      } catch (_) {}
    }
    if (navigator.getBattery) {
      navigator.getBattery().then((bat) => {
        renderDeckBatteryState(Math.round(bat.level * 100), Boolean(bat.charging));
      }).catch(() => {});
    }
  }

  function handleActionAck(ack) {
    if (!ack) return;
    const action = String(ack.action || "");
    const label = action.replace(/^monitor_/, "").replace(/^deck:/, "").replace(/^trackpad:/, "").toUpperCase();
    const detail = ack.detail === "rate_limited" ? "RATE LIMITED" : (ack.detail || label);
    const msg = ack.ok ? `OK · ${detail}` : `ERR · ${detail}`;

    if (action.startsWith("monitor_")) {
      const monAck = document.getElementById("mon-ack");
      if (monAck) monAck.textContent = msg;
    } else if (action.startsWith("trackpad:")) {
      const padStatus = document.getElementById("pad-status");
      if (padStatus) padStatus.textContent = ack.ok ? label.replace(/_/g, " ") : `ERR · ${detail}`;
    } else if (action === "sleep_display") {
      const focusAck = document.getElementById("focus-ack");
      if (focusAck) focusAck.textContent = msg;
    } else {
      const deckAck = document.getElementById("deck-ack");
      const shortAck = document.getElementById("short-ack");
      if (deckAck) deckAck.textContent = msg;
      if (shortAck) shortAck.textContent = msg;
    }
  }

  function bindActionButton(btn) {
    if (!btn || btn.dataset.orbisBound === "1") return;
    btn.dataset.orbisBound = "1";
    const confirmLabel = btn.dataset.confirm;
    const baseLabel = btn.textContent.trim();
    let confirmTimer = null;

    btn.addEventListener("click", () => {
      scheduleHudReturn();
      if (confirmLabel && !btn.classList.contains("armed")) {
        btn.classList.add("armed");
        btn.textContent = confirmLabel;
        const ackId = btn.dataset.action === "sleep_display" ? "focus-ack" : "mon-ack";
        const ackEl = document.getElementById(ackId);
        if (ackEl) ackEl.textContent = "TAP AGAIN TO CONFIRM";
        if (confirmTimer) clearTimeout(confirmTimer);
        confirmTimer = setTimeout(() => {
          btn.classList.remove("armed");
          btn.textContent = baseLabel;
          if (ackEl && ackEl.textContent === "TAP AGAIN TO CONFIRM") {
            ackEl.textContent = btn.dataset.action === "sleep_display" ? "PASSIVE" : "READY";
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
      if (ws && ws.readyState === WebSocket.OPEN && btn.dataset.action) {
        ws.send(JSON.stringify({ type: "action", action: btn.dataset.action }));
      }
    });
  }

  function applyDeckConfig(deck) {
    if (!deck || typeof deck !== "object") return;
    renderDeckButtons("deck-apps-grid", deck.apps || [], 8);
    renderDeckButtons("deck-urls-grid", deck.urls || [], 4);
    renderDeckButtons("deck-quick-grid", deck.quick_actions || [], 4);
  }

  function renderDeckButtons(containerId, items, maxCount) {
    const grid = document.getElementById(containerId);
    if (!grid) return;
    grid.innerHTML = "";
    items.slice(0, maxCount).forEach((item) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ctrl-btn";
      btn.textContent = String(item.label || item.id || "BTN");
      btn.dataset.action = `deck:${item.id}`;
      bindActionButton(btn);
      grid.appendChild(btn);
    });
  }

  function getVisiblePages() {
    return Array.from(document.querySelectorAll("#pager-track .page"))
      .filter((el) => !el.classList.contains("hidden"))
      .sort((a, b) => Number(getComputedStyle(a).order || 0) - Number(getComputedStyle(b).order || 0));
  }

  function rebuildPagerNav() {
    const nav = document.getElementById("pager-nav");
    if (!nav) return;
    nav.innerHTML = "";
    const pages = getVisiblePages();
    pages.forEach((page, idx) => {
      const pill = document.createElement("button");
      pill.type = "button";
      pill.className = "pager-pill" + (idx === currentPageIdx ? " active" : "");
      const dot = document.createElement("span");
      dot.className = "pager-dot";
      const label = document.createElement("span");
      label.textContent = isDeckMode
        ? (page.dataset.deckTitle || page.dataset.pageTitle || "")
        : (page.dataset.pageTitle || "");
      pill.appendChild(dot);
      pill.appendChild(label);
      pill.addEventListener("click", () => goToPage(idx));
      nav.appendChild(pill);
    });
  }

  function updateActiveNavPill(idx) {
    currentPageIdx = idx;
    document.querySelectorAll("#pager-nav .pager-pill").forEach((pill, i) => {
      pill.classList.toggle("active", i === idx);
    });
  }

  function goToPage(idx) {
    const track = document.getElementById("pager-track");
    const pages = getVisiblePages();
    if (!track || !pages.length) return;
    const clamped = Math.max(0, Math.min(pages.length - 1, idx));
    track.scrollTo({ left: clamped * track.clientWidth, behavior: "smooth" });
    updateActiveNavPill(clamped);
    scheduleHudReturn();
  }

  function scheduleHudReturn() {
    if (hudReturnTimer) {
      clearTimeout(hudReturnTimer);
      hudReturnTimer = null;
    }
    if (!isDeckMode && currentPageIdx !== 0) {
      hudReturnTimer = setTimeout(() => {
        goToPage(0);
      }, HUD_IDLE_RETURN_MS);
    }
  }

  function initPager() {
    const track = document.getElementById("pager-track");
    if (!track) return;
    let scrollTick = null;
    track.addEventListener("scroll", () => {
      if (scrollTick) clearTimeout(scrollTick);
      scrollTick = setTimeout(() => {
        const w = track.clientWidth || 1;
        const idx = Math.round(track.scrollLeft / w);
        if (idx !== currentPageIdx) {
          updateActiveNavPill(idx);
          scheduleHudReturn();
        }
      }, 60);
    }, { passive: true });
    ["touchstart", "pointerdown"].forEach((ev) => {
      track.addEventListener(ev, scheduleHudReturn, { passive: true });
    });
    window.addEventListener("resize", () => {
      track.scrollTo({ left: currentPageIdx * (track.clientWidth || 0), behavior: "auto" });
    });
  }

  function renderPomodoro() {
    const mm = pad2(Math.floor(Math.max(0, pomoSecondsLeft) / 60));
    const ss = pad2(Math.max(0, pomoSecondsLeft) % 60);
    const timeStr = `${mm}:${ss}`;
    const stateStr = pomoSecondsLeft === 0
      ? `${pomoMode} DONE`
      : (pomoRunning ? `${pomoMode} · LIVE` : `${pomoMode} · READY`);

    ["pomo-hud-time", "pomo-deck-time"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.textContent = timeStr;
    });
    ["pomo-hud-state", "pomo-deck-state"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.textContent = stateStr;
    });
    document.querySelectorAll('[data-pomo="toggle"]').forEach((btn) => {
      btn.textContent = pomoRunning ? "PAUSE" : "START";
      btn.classList.toggle("active", pomoRunning);
    });
  }

  function initPomodoro() {
    renderPomodoro();
    document.querySelectorAll("[data-pomo]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const cmd = btn.dataset.pomo;
        if (cmd === "toggle") {
          if (pomoRunning) {
            pomoRunning = false;
            if (pomoInterval) {
              clearInterval(pomoInterval);
              pomoInterval = null;
            }
          } else {
            if (pomoSecondsLeft <= 0) {
              pomoSecondsLeft = (pomoMode === "BREAK" ? 5 : 25) * 60;
            }
            pomoRunning = true;
            pomoInterval = setInterval(() => {
              if (pomoSecondsLeft > 0) {
                pomoSecondsLeft -= 1;
              } else {
                pomoRunning = false;
                clearInterval(pomoInterval);
                pomoInterval = null;
              }
              renderPomodoro();
            }, 1000);
          }
        } else if (cmd === "work" || cmd === "reset") {
          pomoRunning = false;
          if (pomoInterval) {
            clearInterval(pomoInterval);
            pomoInterval = null;
          }
          pomoMode = "WORK";
          pomoSecondsLeft = 25 * 60;
        } else if (cmd === "break") {
          pomoRunning = false;
          if (pomoInterval) {
            clearInterval(pomoInterval);
            pomoInterval = null;
          }
          pomoMode = "BREAK";
          pomoSecondsLeft = 5 * 60;
        }
        renderPomodoro();
      });
    });
  }

  function applyCapabilities(msg) {
    clientTier = msg.tier || "wired";
    canControlMonitor = Boolean(msg.capabilities && msg.capabilities.monitor_ddc);
    canTrackpad = Boolean(msg.capabilities && msg.capabilities.trackpad);
    setWsStatus(clientTier === "lan" ? "WIFI LIVE" : "USB LIVE", true);

    const monPage = document.querySelector(".page-monitor");
    if (monPage) {
      monPage.classList.toggle("hidden", isDeckMode || !canControlMonitor);
    }
    const padPage = document.querySelector(".page-trackpad");
    if (padPage) {
      padPage.classList.toggle("hidden", !isDeckMode || !canTrackpad);
    }
    if (!canControlMonitor) {
      document.querySelectorAll('[data-action^="monitor_"], [data-action="sleep_display"]').forEach((btn) => {
        btn.classList.add("hidden");
      });
    }
    rebuildPagerNav();
  }

  function setWsStatus(text, ok) {
    const el = document.getElementById("ws-status");
    if (!el) return;
    el.textContent = text;
    el.className = ok ? "text-ok" : "";
  }

  function onConnected() {
    if (offlineSleepTimer) {
      clearTimeout(offlineSleepTimer);
      offlineSleepTimer = null;
    }
    if (window.OrbisNative && typeof window.OrbisNative.setKeepScreenOn === "function") {
      window.OrbisNative.setKeepScreenOn(true);
    }
    setWsStatus(clientTier === "lan" ? "WIFI LIVE" : "USB LIVE", true);
  }

  function onDisconnected() {
    setWsStatus("MAC OFFLINE", false);
    if (!offlineSleepTimer) {
      offlineSleepTimer = setTimeout(() => {
        if (window.OrbisNative && typeof window.OrbisNative.setKeepScreenOn === "function") {
          window.OrbisNative.setKeepScreenOn(false);
        }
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
    const roleParam = `role=${isDeckMode ? "deck" : "hud"}`;
    const wsQuery = token ? `?token=${encodeURIComponent(token)}&${roleParam}` : `?${roleParam}`;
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
        else if (msg.type === "deck_update") applyDeckConfig(msg.deck);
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

  function initTrackpad() {
    const surface = document.getElementById("trackpad-surface");
    const statusEl = document.getElementById("pad-status");
    const sensBtn = document.getElementById("pad-sens-btn");
    const scrollDirBtn = document.getElementById("pad-scroll-dir-btn");
    const dragBtn = document.getElementById("pad-drag-btn");
    if (!surface) return;

    const sensLevels = [1.0, 1.5, 2.2];
    let sensIdx = 1;
    let naturalScroll = true;
    let dragLocked = false;

    let touchMode = "none"; // "move" | "scroll"
    let maxFingers = 0;
    let startTime = 0;
    let totalTravel = 0;
    let lastX = 0;
    let lastY = 0;
    let lastMidX = 0;
    let lastMidY = 0;
    let lastTapTime = 0;

    let pendingMoveDx = 0;
    let pendingMoveDy = 0;
    let pendingScrollDx = 0;
    let pendingScrollDy = 0;
    let rafScheduled = false;

    function sendPad(payload) {
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify(payload));
      }
    }

    function setDragUI(locked) {
      dragLocked = locked;
      surface.classList.toggle("dragging", locked);
      if (dragBtn) {
        dragBtn.classList.toggle("armed", locked);
        dragBtn.textContent = locked ? "DRAG ON" : "DRAG LOCK";
      }
      if (statusEl) statusEl.textContent = locked ? "DRAG LOCKED" : "READY";
    }

    function flushMotion() {
      rafScheduled = false;
      if (Math.abs(pendingMoveDx) >= 0.3 || Math.abs(pendingMoveDy) >= 0.3) {
        const dx = Math.round(pendingMoveDx * 10) / 10;
        const dy = Math.round(pendingMoveDy * 10) / 10;
        pendingMoveDx = 0;
        pendingMoveDy = 0;
        sendPad({ type: "trackpad", op: "move", dx: dx, dy: dy });
      }
      if (Math.abs(pendingScrollDx) >= 0.4 || Math.abs(pendingScrollDy) >= 0.4) {
        const sdx = Math.round(pendingScrollDx);
        const sdy = Math.round(pendingScrollDy);
        pendingScrollDx = 0;
        pendingScrollDy = 0;
        if (sdx !== 0 || sdy !== 0) {
          sendPad({ type: "trackpad", op: "scroll", dx: sdx, dy: sdy });
        }
      }
    }

    function scheduleFlush() {
      if (!rafScheduled) {
        rafScheduled = true;
        window.requestAnimationFrame(flushMotion);
      }
    }

    function midpoint(t1, t2) {
      return { x: (t1.clientX + t2.clientX) / 2, y: (t1.clientY + t2.clientY) / 2 };
    }

    surface.addEventListener("touchstart", (e) => {
      e.preventDefault();
      e.stopPropagation();
      surface.classList.add("active");
      const count = e.touches.length;
      if (count > maxFingers) maxFingers = count;

      if (count === 1 && touchMode === "none") {
        touchMode = "move";
        startTime = Date.now();
        totalTravel = 0;
        lastX = e.touches[0].clientX;
        lastY = e.touches[0].clientY;
      } else if (count >= 2) {
        if (touchMode === "none") {
          startTime = Date.now();
          totalTravel = 0;
        }
        touchMode = "scroll";
        const m = midpoint(e.touches[0], e.touches[1]);
        lastMidX = m.x;
        lastMidY = m.y;
      }
    }, { passive: false });

    surface.addEventListener("touchmove", (e) => {
      e.preventDefault();
      e.stopPropagation();
      const count = e.touches.length;
      if (count === 1 && touchMode === "move") {
        const tx = e.touches[0].clientX;
        const ty = e.touches[0].clientY;
        const rawDx = tx - lastX;
        const rawDy = ty - lastY;
        lastX = tx;
        lastY = ty;
        totalTravel += Math.hypot(rawDx, rawDy);
        const gain = sensLevels[sensIdx];
        pendingMoveDx += rawDx * gain;
        pendingMoveDy += rawDy * gain;
        scheduleFlush();
      } else if (count >= 2) {
        touchMode = "scroll";
        const m = midpoint(e.touches[0], e.touches[1]);
        const rawDx = m.x - lastMidX;
        const rawDy = m.y - lastMidY;
        lastMidX = m.x;
        lastMidY = m.y;
        totalTravel += Math.hypot(rawDx, rawDy);
        const dir = naturalScroll ? 1 : -1;
        pendingScrollDx += rawDx * dir * 1.4;
        pendingScrollDy += rawDy * dir * 1.4;
        scheduleFlush();
      }
    }, { passive: false });

    surface.addEventListener("touchend", (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (e.touches.length > 0) {
        if (e.touches.length === 1) {
          lastX = e.touches[0].clientX;
          lastY = e.touches[0].clientY;
        }
        return;
      }
      surface.classList.remove("active");
      flushMotion();
      const dt = Date.now() - startTime;
      if (maxFingers >= 2 && dt < 260 && totalTravel < 14) {
        sendPad({ type: "trackpad", op: "right_click" });
      } else if (maxFingers === 1 && dt < 220 && totalTravel < 10) {
        const now = Date.now();
        if (dragLocked) {
          sendPad({ type: "trackpad", op: "drag_end" });
          setDragUI(false);
          lastTapTime = 0;
        } else if (now - lastTapTime < 280) {
          sendPad({ type: "trackpad", op: "double_click" });
          lastTapTime = 0;
        } else {
          sendPad({ type: "trackpad", op: "click" });
          lastTapTime = now;
        }
      }
      touchMode = "none";
      maxFingers = 0;
    }, { passive: false });

    surface.addEventListener("touchcancel", () => {
      surface.classList.remove("active");
      touchMode = "none";
      maxFingers = 0;
      pendingMoveDx = 0;
      pendingMoveDy = 0;
      pendingScrollDx = 0;
      pendingScrollDy = 0;
    });

    if (sensBtn) {
      sensBtn.addEventListener("click", () => {
        sensIdx = (sensIdx + 1) % sensLevels.length;
        sensBtn.textContent = `${sensLevels[sensIdx].toFixed(1)}X`;
      });
    }

    if (scrollDirBtn) {
      scrollDirBtn.addEventListener("click", () => {
        naturalScroll = !naturalScroll;
        scrollDirBtn.textContent = naturalScroll ? "NATURAL" : "CLASSIC";
        scrollDirBtn.classList.toggle("active", !naturalScroll);
      });
    }

    document.querySelectorAll("[data-pad-btn]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mode = btn.dataset.padBtn;
        btn.classList.add("flash");
        setTimeout(() => btn.classList.remove("flash"), 160);
        if (mode === "click") {
          sendPad({ type: "trackpad", op: "click" });
        } else if (mode === "right_click") {
          sendPad({ type: "trackpad", op: "right_click" });
        } else if (mode === "drag_toggle") {
          if (dragLocked) {
            sendPad({ type: "trackpad", op: "drag_end" });
            setDragUI(false);
          } else {
            sendPad({ type: "trackpad", op: "drag_start" });
            setDragUI(true);
          }
        } else if (mode === "scroll_up") {
          sendPad({ type: "trackpad", op: "scroll", dx: 0, dy: 48 });
        } else if (mode === "scroll_down") {
          sendPad({ type: "trackpad", op: "scroll", dx: 0, dy: -48 });
        }
      });
    });
  }

  function initModeAndButtons() {
    const params = new URLSearchParams(location.search);
    isDeckMode = params.get("mode") === "deck";
    document.body.classList.toggle("mode-deck", isDeckMode);

    const track = document.getElementById("pager-track");
    const hudPage = document.querySelector(".page-hud");
    if (track && hudPage) {
      if (isDeckMode) {
        track.appendChild(hudPage);
      } else if (track.firstElementChild !== hudPage) {
        track.insertBefore(hudPage, track.firstElementChild);
      }
    }

    document.querySelectorAll(".page-deck, .page-shortcuts, .page-trackpad").forEach((el) => {
      el.classList.toggle("hidden", !isDeckMode);
    });
    document.querySelectorAll(".page-monitor, .page-focus").forEach((el) => {
      el.classList.toggle("hidden", isDeckMode);
    });

    if (track) {
      track.scrollLeft = 0;
    }
    currentPageIdx = 0;

    document.querySelectorAll(".ctrl-btn[data-action]").forEach(bindActionButton);
    rebuildPagerNav();
    if (isDeckMode) {
      updateLocalDeckBattery();
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    if (window.OrbisBurnIn && typeof window.OrbisBurnIn.init === "function") {
      window.OrbisBurnIn.init();
    }
    initModeAndButtons();
    initPager();
    initPomodoro();
    initTrackpad();
    updateClock();
    updateNativeSensorStatus();
    setInterval(updateClock, 1000);
    setInterval(updateNativeSensorStatus, 2500);
    setInterval(updateLocalDeckBattery, 10000);
    connectWS();
  });
})();
