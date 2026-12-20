/* Orbis Client Runtime (v0.6)
 * - ES2018 compatible (safe for Android 9 WebView 79 + Android 12 WebView)
 * - 7 StandBy-inspired HUD clock faces + Monday-first calendars
 * - 6 color palettes + ambient-lux hysteresis Night Mode + Chessboard OLED protection
 * - Strict hud vs deck telemetry separation + Alert-only Moto health pill + Wireless Trackpad
 */

(function () {
  const MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December"
  ];
  const DAYS_SHORT = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"];
  const FACE_ORDER = [
    "duo_perimeter",
    "duo_telemetry",
    "split_blocks",
    "neon_tube",
    "bold_digital",
    "outline_ambient",
    "analog_duo"
  ];
  const FACE_LABELS = {
    duo_perimeter: "PERIMETER DUO",
    duo_telemetry: "STUDIO TELEMETRY",
    split_blocks: "4-COL SPLIT",
    neon_tube: "NEON TUBE",
    bold_digital: "BOLD DIGITAL",
    outline_ambient: "OUTLINE AMBIENT",
    analog_duo: "ANALOG DUO"
  };

  const OFFLINE_SLEEP_MS = 20000;
  const HUD_IDLE_RETURN_MS = 20000;
  const CHROME_HIDE_MS = 4000;

  let lastRenderedDayKey = "";
  let ws = null;
  let wsConnected = false;
  let reconnectTimer = null;
  let offlineSleepTimer = null;
  let hudReturnTimer = null;
  let chromeHideTimer = null;
  let toastTimer = null;

  let isDeckMode = false;
  let clientTier = "wired";
  let canControlMonitor = true;
  let canTrackpad = false;
  let currentPageIdx = 0;

  let currentTheme = {
    clock_face: "duo_perimeter",
    duo_right: "calendar",
    palette: "amber",
    night_mode: "auto",
    deck_night_mode: "off",
    night_lux_threshold: 2.0,
    night_start: "20:00",
    night_end: "07:00",
    burnin_mesh: "chessboard",
    auto_hide_controls: true,
    standalone_mode: true,
    active_start: "08:00",
    active_end: "24:00",
    power_guard_pct: 35,
    dark_sleep_enabled: false,
    dark_sleep_lux: 0.5,
    dark_sleep_min: 10,
    day_min_brightness: 0.24,
    night_min_brightness: 0.12,
    proximity_wake: true
  };
  let nightActive = false;
  let darkSinceMs = 0;
  let brightSinceMs = 0;
  let wsDisconnectedAt = Date.now();
  let offlineFallbackActive = false;
  let macAwakeFlag = true;
  let currentHost = { os: "macos", label: "MAC" };
  let lastHudFault = "";
  let latestHudPhone = null;

  const PALETTE_ORDER = ["amber", "lavender", "emerald", "cyan", "coral", "mono"];
  const NIGHT_ORDER = ["auto", "on", "off"];
  const NIGHT_ENTER_MS = 4000;
  const NIGHT_EXIT_MS = 1000;
  const OFFLINE_FALLBACK_MS = 10000;
  const PREFS_STORAGE_KEY = "orbis_theme_prefs_v1";

  let perimeterTicksBuilt = false;
  let perimeterTicks = [];
  let analogBuilt = false;
  let analogHourHand = null;
  let analogMinHand = null;
  let analogSecHand = null;

  function pad2(n) {
    return String(n).padStart(2, "0");
  }

  function formatRate(kbps) {
    if (kbps >= 1024) {
      return `${(kbps / 1024).toFixed(1)}M`;
    }
    return `${Math.round(kbps)}K`;
  }

  function setAllText(selector, text) {
    document.querySelectorAll(selector).forEach((el) => {
      if (el.textContent !== text) {
        el.textContent = text;
      }
    });
  }

  function buildPerimeterSvg() {
    if (perimeterTicksBuilt) return;
    const svg = document.getElementById("perimeter-svg");
    if (!svg) return;
    perimeterTicksBuilt = true;
    const ns = "http://www.w3.org/2000/svg";
    svg.innerHTML = "";
    perimeterTicks = [];

    // 60 radial ticks around a rounded-corner square path inside 240x240 viewBox
    const cx = 120;
    const cy = 120;
    const outerR = 112;
    const innerR = 96;

    for (let i = 0; i < 60; i++) {
      const angle = ((i / 60) * 360 - 90) * (Math.PI / 180);
      const ca = Math.cos(angle);
      const sa = Math.sin(angle);
      const boxScale = 1 / Math.max(Math.abs(ca), Math.abs(sa));
      const sqWeight = 0.72;
      const radialFactor = 1 + (boxScale - 1) * sqWeight;
      const r1 = Math.min(114, innerR * radialFactor);
      const r2 = Math.min(117, outerR * radialFactor);

      const line = document.createElementNS(ns, "line");
      line.setAttribute("x1", (cx + ca * r1).toFixed(1));
      line.setAttribute("y1", (cy + sa * r1).toFixed(1));
      line.setAttribute("x2", (cx + ca * r2).toFixed(1));
      line.setAttribute("y2", (cy + sa * r2).toFixed(1));
      line.setAttribute("stroke-width", i % 5 === 0 ? "3" : "2.1");
      line.setAttribute("stroke-linecap", "round");
      line.setAttribute("stroke", "#2a2722");
      svg.appendChild(line);
      perimeterTicks.push(line);
    }
  }

  function updatePerimeterSeconds(sec) {
    if (!perimeterTicksBuilt) buildPerimeterSvg();
    for (let i = 0; i < perimeterTicks.length; i++) {
      const active = i <= sec;
      perimeterTicks[i].setAttribute("stroke", active ? "var(--fg)" : "#26231e");
      perimeterTicks[i].setAttribute("opacity", active ? "0.92" : "0.7");
    }
  }

  function buildAnalogSvg() {
    if (analogBuilt) return;
    const svg = document.getElementById("analog-svg");
    if (!svg) return;
    analogBuilt = true;
    const ns = "http://www.w3.org/2000/svg";
    svg.innerHTML = "";

    const ring = document.createElementNS(ns, "circle");
    ring.setAttribute("cx", "110");
    ring.setAttribute("cy", "110");
    ring.setAttribute("r", "102");
    ring.setAttribute("fill", "#050505");
    ring.setAttribute("stroke", "var(--hairline)");
    ring.setAttribute("stroke-width", "1.5");
    svg.appendChild(ring);

    for (let i = 0; i < 60; i++) {
      const a = ((i / 60) * 360 - 90) * (Math.PI / 180);
      const isHour = i % 5 === 0;
      const r1 = isHour ? 86 : 93;
      const r2 = 98;
      const tick = document.createElementNS(ns, "line");
      tick.setAttribute("x1", (110 + Math.cos(a) * r1).toFixed(1));
      tick.setAttribute("y1", (110 + Math.sin(a) * r1).toFixed(1));
      tick.setAttribute("x2", (110 + Math.cos(a) * r2).toFixed(1));
      tick.setAttribute("y2", (110 + Math.sin(a) * r2).toFixed(1));
      tick.setAttribute("stroke", isHour ? "var(--fg)" : "var(--fg-dim)");
      tick.setAttribute("stroke-width", isHour ? "2.6" : "1.2");
      tick.setAttribute("stroke-linecap", "round");
      svg.appendChild(tick);
    }

    function mkHand(stroke, width, y2) {
      const h = document.createElementNS(ns, "line");
      h.setAttribute("x1", "110");
      h.setAttribute("y1", "110");
      h.setAttribute("x2", "110");
      h.setAttribute("y2", String(y2));
      h.setAttribute("stroke", stroke);
      h.setAttribute("stroke-width", String(width));
      h.setAttribute("stroke-linecap", "round");
      svg.appendChild(h);
      return h;
    }

    analogHourHand = mkHand("var(--fg)", 5.5, 58);
    analogMinHand = mkHand("var(--fg)", 3.5, 34);
    analogSecHand = mkHand("var(--accent)", 1.8, 28);

    const hub = document.createElementNS(ns, "circle");
    hub.setAttribute("cx", "110");
    hub.setAttribute("cy", "110");
    hub.setAttribute("r", "4.5");
    hub.setAttribute("fill", "var(--accent)");
    svg.appendChild(hub);
  }

  function updateAnalogHands(h24, mins, secs) {
    if (!analogBuilt) buildAnalogSvg();
    const hourDeg = ((h24 % 12) + mins / 60) * 30;
    const minDeg = (mins + secs / 60) * 6;
    const secDeg = secs * 6;
    if (analogHourHand) analogHourHand.setAttribute("transform", `rotate(${hourDeg.toFixed(1)} 110 110)`);
    if (analogMinHand) analogMinHand.setAttribute("transform", `rotate(${minDeg.toFixed(1)} 110 110)`);
    if (analogSecHand) analogSecHand.setAttribute("transform", `rotate(${secDeg.toFixed(1)} 110 110)`);
  }

  function renderCalendar(year, month) {
    const titleStr = `${MONTHS[month]} ${year}`;
    setAllText(".js-cal-title", titleStr);

    const today = new Date();
    const isCurrentMonth = today.getFullYear() === year && today.getMonth() === month;
    // Monday-first index (Mon=0 .. Sun=6)
    const firstDow = (new Date(year, month, 1).getDay() + 6) % 7;
    const daysInMonth = new Date(year, month + 1, 0).getDate();
    const prevMonthDays = new Date(year, month, 0).getDate();
    const totalCells = firstDow + daysInMonth > 35 ? 42 : 35;

    document.querySelectorAll(".js-cal-days").forEach((daysEl) => {
      daysEl.innerHTML = "";
      for (let i = 0; i < totalCells; i++) {
        const cell = document.createElement("div");
        cell.className = "cal-day";
        if (i % 7 >= 5) {
          cell.classList.add("weekend");
        }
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
    });
  }

  function updateClock() {
    const now = new Date();
    const h24 = now.getHours();
    const h12 = h24 % 12 || 12;
    const mins = now.getMinutes();
    const secs = now.getSeconds();
    const ampm = h24 >= 12 ? "PM" : "AM";

    const hmPad = `${pad2(h12)}:${pad2(mins)}`;
    const hmCompact = `${h12}:${pad2(mins)}`;
    const dateStr =
      `${DAYS_SHORT[now.getDay()]} · ${MONTHS[now.getMonth()].slice(0, 3).toUpperCase()} ${pad2(now.getDate())} · ${now.getFullYear()}`;

    setAllText(".js-clock-hm", hmPad);
    setAllText(".js-clock-compact", hmCompact);
    setAllText(".js-clock-ampm", ampm);
    setAllText(".js-clock-date", dateStr);
    setAllText(".js-day-short", DAYS_SHORT[now.getDay()]);
    setAllText(".js-day-num", String(now.getDate()));

    const hStr = pad2(h12);
    const mStr = pad2(mins);
    const d0 = document.getElementById("split-d0");
    const d1 = document.getElementById("split-d1");
    const d2 = document.getElementById("split-d2");
    const d3 = document.getElementById("split-d3");
    if (d0) d0.textContent = hStr[0];
    if (d1) d1.textContent = hStr[1];
    if (d2) d2.textContent = mStr[0];
    if (d3) d3.textContent = mStr[1];

    updatePerimeterSeconds(secs);
    updateAnalogHands(h24, mins, secs);

    const dayKey = `${now.getFullYear()}-${now.getMonth()}-${now.getDate()}`;
    if (dayKey !== lastRenderedDayKey) {
      lastRenderedDayKey = dayKey;
      renderCalendar(now.getFullYear(), now.getMonth());
    }
  }

  function loadSavedPrefs() {
    let raw = "";
    if (window.OrbisNative && typeof window.OrbisNative.loadLocalPrefs === "function") {
      try {
        raw = String(window.OrbisNative.loadLocalPrefs() || "");
      } catch (_) {}
    }
    if (!raw && window.localStorage) {
      try {
        raw = String(window.localStorage.getItem(PREFS_STORAGE_KEY) || "");
      } catch (_) {}
    }
    if (!raw) return null;
    try {
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : null;
    } catch (_) {
      return null;
    }
  }

  function persistPrefsLocal(themeObj) {
    let raw = "";
    try {
      raw = JSON.stringify(themeObj);
    } catch (_) {
      return;
    }
    if (window.localStorage) {
      try {
        window.localStorage.setItem(PREFS_STORAGE_KEY, raw);
      } catch (_) {}
    }
    if (window.OrbisNative && typeof window.OrbisNative.saveLocalPrefs === "function") {
      try {
        window.OrbisNative.saveLocalPrefs(raw);
      } catch (_) {}
    }
  }

  function syncPowerPolicyToNative() {
    if (isDeckMode) return;
    if (window.OrbisNative && typeof window.OrbisNative.setPowerPolicy === "function") {
      try {
        window.OrbisNative.setPowerPolicy(JSON.stringify({
          standalone_mode: currentTheme.standalone_mode !== false,
          active_start: currentTheme.active_start || "08:00",
          active_end: currentTheme.active_end || "24:00",
          power_guard_pct: currentTheme.power_guard_pct != null ? Number(currentTheme.power_guard_pct) : 35,
          dark_sleep_enabled: currentTheme.dark_sleep_enabled === true,
          dark_sleep_lux: currentTheme.dark_sleep_lux != null ? Number(currentTheme.dark_sleep_lux) : 0.5,
          dark_sleep_min: currentTheme.dark_sleep_min != null ? Number(currentTheme.dark_sleep_min) : 10,
          day_min_brightness: currentTheme.day_min_brightness != null ? Number(currentTheme.day_min_brightness) : 0.24,
          night_min_brightness: currentTheme.night_min_brightness != null ? Number(currentTheme.night_min_brightness) : 0.12,
          night_start: currentTheme.night_start || "20:00",
          night_end: currentTheme.night_end || "07:00",
          burnin_mesh: currentTheme.burnin_mesh || "chessboard",
          proximity_wake: currentTheme.proximity_wake !== false
        }));
      } catch (_) {}
    }
  }

  function notifyNativeHostOnline() {
    if (isDeckMode) return;
    if (window.OrbisNative && typeof window.OrbisNative.setHostOnline === "function") {
      try {
        window.OrbisNative.setHostOnline(Boolean(wsConnected && macAwakeFlag));
      } catch (_) {}
    }
  }

  function parseMinutesHhMm(str, fallback) {
    if (!str) return fallback;
    const parts = String(str).trim().split(":");
    if (parts.length !== 2) return fallback;
    const h = parseInt(parts[0], 10);
    const m = parseInt(parts[1], 10);
    if (!isFinite(h) || !isFinite(m) || h < 0 || h > 23 || m < 0 || m > 59) return fallback;
    return h * 60 + m;
  }

  function isWithinNightWindow() {
    const startMin = parseMinutesHhMm(currentTheme.night_start || "20:00", 20 * 60);
    const endMin = parseMinutesHhMm(currentTheme.night_end || "07:00", 7 * 60);
    if (startMin === endMin) return true;
    const now = new Date();
    const curMin = now.getHours() * 60 + now.getMinutes();
    if (startMin < endMin) {
      return curMin >= startMin && curMin < endMin;
    }
    return curMin >= startMin || curMin < endMin;
  }

  function evaluateNightMode(rawLux) {
    const mode = isDeckMode
      ? (currentTheme.deck_night_mode || "off")
      : (currentTheme.night_mode || "auto");
    const thresh = Number(currentTheme.night_lux_threshold != null ? currentTheme.night_lux_threshold : 2.0);
    const now = Date.now();
    let nextNight = nightActive;

    if (mode === "on") {
      nextNight = true;
      darkSinceMs = 0;
      brightSinceMs = 0;
    } else if (mode === "off") {
      nextNight = false;
      darkSinceMs = 0;
      brightSinceMs = 0;
    } else if (!isWithinNightWindow()) {
      // Prevent shaded daytime indoor readings (~1 lux) from turning HUD red
      nextNight = false;
      darkSinceMs = 0;
      brightSinceMs = 0;
    } else {
      // Treat uninitialized sensor (-1) as dark inside night window so Red Night Mode engages reliably
      const effLux = (rawLux != null && rawLux < 0) ? 0 : rawLux;
      if (effLux != null && effLux >= 0) {
        if (!nightActive) {
          brightSinceMs = 0;
          if (effLux <= thresh) {
            if (!darkSinceMs) darkSinceMs = now;
            if (now - darkSinceMs >= NIGHT_ENTER_MS) {
              nextNight = true;
              darkSinceMs = 0;
            }
          } else {
            darkSinceMs = 0;
          }
        } else {
          darkSinceMs = 0;
          if (effLux >= 15) {
            nextNight = false;
            brightSinceMs = 0;
          } else if (effLux >= thresh + 1.5) {
            if (!brightSinceMs) brightSinceMs = now;
            if (now - brightSinceMs >= NIGHT_EXIT_MS) {
              nextNight = false;
              brightSinceMs = 0;
            }
          } else {
            brightSinceMs = 0;
          }
        }
      }
    }

    if (nextNight !== nightActive) {
      nightActive = nextNight;
      document.body.classList.toggle("night-mode", nightActive);
    }
  }

  function checkOfflineTelemetryFallback() {
    if (isDeckMode) return;
    const tag = document.getElementById("hud-standalone-tag");
    const wantFallback =
      currentTheme.standalone_mode !== false &&
      !wsConnected &&
      wsDisconnectedAt > 0 &&
      (Date.now() - wsDisconnectedAt >= OFFLINE_FALLBACK_MS);
    if (tag) {
      tag.classList.toggle("hidden", wsConnected);
    }
    if (wantFallback !== offlineFallbackActive) {
      const enteringFallback = wantFallback && !offlineFallbackActive;
      offlineFallbackActive = wantFallback;
      applyThemeVisuals();
      if (enteringFallback && currentPageIdx !== 0) {
        goToPage(0);
      }
    }
  }

  function updateNativeSensorStatus() {
    const luxEl = document.getElementById("lux-status");
    let rawLux = null;
    let brt = null;
    if (window.OrbisNative) {
      try {
        if (typeof window.OrbisNative.getRawAmbientLux === "function") {
          rawLux = window.OrbisNative.getRawAmbientLux();
        } else if (typeof window.OrbisNative.getAmbientLux === "function") {
          rawLux = window.OrbisNative.getAmbientLux();
        }
        brt = typeof window.OrbisNative.getBrightness === "function" ? window.OrbisNative.getBrightness() : null;
      } catch (_) {}
    }
    evaluateNightMode(rawLux);
    checkOfflineTelemetryFallback();
    if (isDeckMode && luxEl) {
      const brtPct = brt != null ? Math.round(brt * 100) : "--";
      luxEl.textContent = `BRT ${brtPct}%`;
    }
  }

  function refreshHudFaultAlert() {
    if (isDeckMode) return;
    const pill = document.getElementById("hud-alert-pill");
    if (!pill) return;
    let msg = "";
    const standaloneOn = currentTheme.standalone_mode !== false;
    if (!wsConnected && !standaloneOn) {
      msg = "MAC OFFLINE";
    } else if (latestHudPhone && latestHudPhone.connected && latestHudPhone.capacity != null) {
      const cap = Number(latestHudPhone.capacity);
      const ma = latestHudPhone.current_ma != null ? Number(latestHudPhone.current_ma) : 0;
      const temp = latestHudPhone.temp_c != null ? Number(latestHudPhone.temp_c) : 0;
      if (temp >= 38.0) {
        msg = `BATTERY WARM · ${temp.toFixed(1)}°C`;
      } else if (cap >= 85 && ma > 200) {
        msg = `BYPASS FAULT · ${cap}% +${ma} mA`;
      } else if (cap <= 25) {
        msg = `BATTERY LOW · ${cap}%`;
      }
    }
    if (msg !== lastHudFault) {
      lastHudFault = msg;
      pill.textContent = msg;
      pill.classList.toggle("hidden", !msg);
    }
  }

  function showFaceToast(faceKey) {
    const toast = document.getElementById("face-toast");
    if (!toast) return;
    toast.textContent = FACE_LABELS[faceKey] || faceKey.toUpperCase();
    toast.classList.remove("hidden");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toast.classList.add("hidden");
    }, 1800);
  }

  function showHudChrome() {
    if (isDeckMode) return;
    const nav = document.getElementById("hud-floating-nav");
    const rail = document.getElementById("face-rail");
    if (nav) nav.classList.add("visible");
    if (rail && currentPageIdx === 0) rail.classList.add("visible");

    if (chromeHideTimer) {
      clearTimeout(chromeHideTimer);
      chromeHideTimer = null;
    }
    if (currentTheme.auto_hide_controls && currentPageIdx === 0) {
      chromeHideTimer = setTimeout(() => {
        if (nav) nav.classList.remove("visible");
        if (rail) rail.classList.remove("visible");
      }, CHROME_HIDE_MS);
    }
  }

  function renderFaceRail() {
    const rail = document.getElementById("face-rail");
    if (!rail) return;
    rail.innerHTML = "";
    const active = currentTheme.clock_face || "duo_perimeter";
    FACE_ORDER.forEach((faceKey) => {
      const dot = document.createElement("span");
      dot.className = "face-rail-dot" + (faceKey === active ? " active" : "");
      rail.appendChild(dot);
    });
  }

  function applyThemeVisuals() {
    const palette = currentTheme.palette || "amber";
    let face = FACE_ORDER.indexOf(currentTheme.clock_face) >= 0 ? currentTheme.clock_face : "duo_perimeter";
    let duoRight = currentTheme.duo_right || "calendar";

    // When Mac is offline in standalone mode, swap empty telemetry panels to clean Calendar
    if (!isDeckMode && offlineFallbackActive) {
      if (face === "duo_telemetry") {
        face = "duo_perimeter";
      }
      if (duoRight === "telemetry" || duoRight === "media") {
        duoRight = "calendar";
      }
    }

    document.body.setAttribute("data-palette", palette);
    document.body.setAttribute("data-clock-face", face);
    document.body.setAttribute("data-duo-right", duoRight);

    document.querySelectorAll(".face-view").forEach((el) => {
      el.classList.toggle("hidden", el.dataset.face !== face);
    });

    document.querySelectorAll(".duo-widget").forEach((el) => {
      const show =
        (duoRight === "calendar" && el.classList.contains("duo-w-calendar")) ||
        (duoRight === "telemetry" && el.classList.contains("duo-w-telemetry")) ||
        (duoRight === "media" && el.classList.contains("duo-w-media"));
      el.classList.toggle("hidden", !show);
    });

    if (window.OrbisBurnIn && typeof window.OrbisBurnIn.setMeshMode === "function") {
      window.OrbisBurnIn.setMeshMode(isDeckMode ? "off" : (currentTheme.burnin_mesh || "chessboard"));
    }
    evaluateNightMode(null);
    renderFaceRail();
    if (!isDeckMode && currentTheme.auto_hide_controls === false) {
      showHudChrome();
    }
  }

  function applyTheme(theme, skipSave) {
    if (!theme || typeof theme !== "object") return;
    currentTheme = Object.assign({}, currentTheme, theme);
    applyThemeVisuals();
    syncPowerPolicyToNative();
    refreshHudFaultAlert();
    if (!skipSave) {
      persistPrefsLocal(currentTheme);
    }
  }

  function applyHostInfo(host) {
    if (host && typeof host === "object") {
      const osVal = String(host.os || "macos").toLowerCase();
      const labelVal = String(host.label || (osVal === "linux" ? "KUBUNTU" : "MAC")).toUpperCase();
      currentHost = { os: osVal, label: labelVal };
    }
    const pill = document.getElementById("host-os-pill");
    if (pill) {
      pill.setAttribute("data-os", currentHost.os === "linux" ? "linux" : "macos");
      const labelEl = pill.querySelector(".js-host-label");
      if (labelEl && labelEl.textContent !== currentHost.label) {
        labelEl.textContent = currentHost.label;
      }
      pill.classList.toggle("hidden", !wsConnected);
    }
    const monTitle = document.getElementById("mon-host-title");
    if (monTitle) {
      monTitle.textContent = `MONITOR DDC/CI · ${currentHost.label}`;
    }
    const sleepBtn = document.getElementById("btn-host-sleep");
    if (sleepBtn) {
      sleepBtn.dataset.confirm = `SLEEP ${currentHost.label}?`;
      sleepBtn.dataset.baseLabel = `${currentHost.label} SLEEP`;
      if (!sleepBtn.classList.contains("armed")) {
        sleepBtn.textContent = `${currentHost.label} SLEEP`;
      }
    }
    setAllText(".js-host-telem-title", `${currentHost.label} TELEMETRY`);
  }

  function applyTelemetry(data) {
    if (!data || data.type !== "telemetry") return;
    if (data.host) {
      applyHostInfo(data.host);
    }

    const mac = data.mac || {};
    const ram = mac.ram || {};
    const net = mac.net || {};
    const media = data.media || {};

    const cpuPct = mac.cpu_pct != null ? Number(mac.cpu_pct) : 0;
    setAllText(".js-stat-cpu", `${cpuPct.toFixed(1)}%`);
    document.querySelectorAll(".js-bar-cpu").forEach((bar) => {
      bar.style.width = `${Math.min(100, Math.max(0, cpuPct))}%`;
      bar.classList.toggle("high", cpuPct >= 80);
    });

    const ramPct = ram.pct != null ? Number(ram.pct) : 0;
    const ramText = ram.used_gb != null ? `${ram.used_gb}/${ram.total_gb} GB (${Math.round(ramPct)}%)` : "-- / -- GB";
    setAllText(".js-stat-ram", ramText);
    document.querySelectorAll(".js-bar-ram").forEach((bar) => {
      bar.style.width = `${Math.min(100, Math.max(0, ramPct))}%`;
      bar.classList.toggle("high", ramPct >= 85);
    });

    setAllText(".js-stat-net", `↓${formatRate(net.down_kbps || 0)} ↑${formatRate(net.up_kbps || 0)}`);
    const activeApp = mac.active_app || "--";
    setAllText(".js-stat-app", activeApp);
    const deckAppNow = document.getElementById("deck-app-now");
    if (deckAppNow) deckAppNow.textContent = `ACTIVE: ${activeApp}`;

    if (Array.isArray(mac.load_avg) && mac.load_avg.length === 3) {
      setAllText(".js-stat-load", mac.load_avg.map((v) => Number(v).toFixed(2)).join(" · "));
    }

    const mediaSummary = media.title
      ? (media.artist ? `${media.title} — ${media.artist}` : media.title)
      : "MEDIA STANDBY";
    const isPlaying = media.state === "playing";
    setAllText(".js-media-text", mediaSummary);
    setAllText(".js-media-title", media.title || "MEDIA STANDBY");
    setAllText(".js-media-artist", media.artist || "Mac Audio Output");
    setAllText(".js-media-state-label", isPlaying ? "PLAYING" : "STANDBY");
    document.querySelectorAll(".js-media-dot").forEach((dot) => {
      dot.classList.toggle("playing", isPlaying);
    });

    if (!isDeckMode) {
      latestHudPhone = data.hud_device || data.phone || null;
      if (typeof mac.awake === "boolean") {
        macAwakeFlag = mac.awake;
        notifyNativeHostOnline();
      }
      refreshHudFaultAlert();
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
    if (pct == null || pct < 0) {
      if (phoneEl) phoneEl.textContent = "DECK --%";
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
        btn.textContent = btn.dataset.confirm || confirmLabel;
        const ackEl = document.getElementById("mon-ack");
        if (ackEl) ackEl.textContent = "TAP AGAIN TO CONFIRM";
        if (confirmTimer) clearTimeout(confirmTimer);
        confirmTimer = setTimeout(() => {
          btn.classList.remove("armed");
          btn.textContent = btn.dataset.baseLabel || baseLabel;
          if (ackEl && ackEl.textContent === "TAP AGAIN TO CONFIRM") {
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
        btn.textContent = btn.dataset.baseLabel || baseLabel;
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
      .filter((el) => !el.classList.contains("hidden"));
  }

  function buildNavPills(container) {
    if (!container) return;
    container.innerHTML = "";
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
      container.appendChild(pill);
    });
  }

  function rebuildPagerNav() {
    buildNavPills(document.getElementById("pager-nav"));
    buildNavPills(document.getElementById("hud-floating-pages"));
  }

  function updateActiveNavPill(idx) {
    currentPageIdx = idx;
    document.querySelectorAll("#pager-nav .pager-pill, #hud-floating-pages .pager-pill").forEach((pill, i) => {
      const total = getVisiblePages().length || 1;
      pill.classList.toggle("active", (i % total) === idx);
    });
  }

  function initHudQuickControls() {
    if (isDeckMode) return;
    const faceBtn = document.getElementById("hud-quick-face");
    const palBtn = document.getElementById("hud-quick-palette");
    const nightBtn = document.getElementById("hud-quick-night");

    if (faceBtn) {
      faceBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        const curIdx = Math.max(0, FACE_ORDER.indexOf(currentTheme.clock_face));
        const nextFace = FACE_ORDER[(curIdx + 1) % FACE_ORDER.length];
        applyTheme({ clock_face: nextFace });
        showFaceToast(nextFace);
        showHudChrome();
        if (ws && ws.readyState === WebSocket.OPEN && clientTier === "wired") {
          ws.send(JSON.stringify({ type: "set_theme", theme: { clock_face: nextFace } }));
        }
      });
    }
    if (palBtn) {
      palBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        const curIdx = Math.max(0, PALETTE_ORDER.indexOf(currentTheme.palette));
        const nextPal = PALETTE_ORDER[(curIdx + 1) % PALETTE_ORDER.length];
        applyTheme({ palette: nextPal });
        showHudChrome();
        if (ws && ws.readyState === WebSocket.OPEN && clientTier === "wired") {
          ws.send(JSON.stringify({ type: "set_theme", theme: { palette: nextPal } }));
        }
      });
    }
    if (nightBtn) {
      nightBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        const curIdx = Math.max(0, NIGHT_ORDER.indexOf(currentTheme.night_mode));
        const nextNight = NIGHT_ORDER[(curIdx + 1) % NIGHT_ORDER.length];
        applyTheme({ night_mode: nextNight });
        nightBtn.textContent = `NIGHT:${nextNight.toUpperCase()}`;
        showHudChrome();
        if (ws && ws.readyState === WebSocket.OPEN && clientTier === "wired") {
          ws.send(JSON.stringify({ type: "set_theme", theme: { night_mode: nextNight } }));
        }
      });
    }
  }

  function goToPage(idx) {
    const track = document.getElementById("pager-track");
    const pages = getVisiblePages();
    if (!track || !pages.length) return;
    const clamped = Math.max(0, Math.min(pages.length - 1, idx));
    track.scrollTo({ left: clamped * track.clientWidth, behavior: "smooth" });
    updateActiveNavPill(clamped);
    scheduleHudReturn();
    showHudChrome();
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
          showHudChrome();
        }
      }, 60);
    }, { passive: true });
    ["touchstart", "pointerdown", "click"].forEach((ev) => {
      track.addEventListener(ev, () => {
        scheduleHudReturn();
        showHudChrome();
      }, { passive: true });
    });
    window.addEventListener("resize", () => {
      track.scrollTo({ left: currentPageIdx * (track.clientWidth || 0), behavior: "auto" });
    });
  }

  function initVerticalFaceSwipe() {
    if (isDeckMode) return;
    const stage = document.getElementById("hud-face-stage");
    if (!stage) return;
    let startX = 0;
    let startY = 0;
    let tracking = false;

    stage.addEventListener("touchstart", (e) => {
      if (e.touches.length !== 1) return;
      startX = e.touches[0].clientX;
      startY = e.touches[0].clientY;
      tracking = true;
    }, { passive: true });

    stage.addEventListener("touchend", (e) => {
      if (!tracking || !e.changedTouches.length) return;
      tracking = false;
      const dx = e.changedTouches[0].clientX - startX;
      const dy = e.changedTouches[0].clientY - startY;
      if (Math.abs(dy) < 48 || Math.abs(dy) <= Math.abs(dx) * 1.25) {
        return;
      }
      const curIdx = Math.max(0, FACE_ORDER.indexOf(currentTheme.clock_face));
      const nextIdx = dy < 0
        ? (curIdx + 1) % FACE_ORDER.length
        : (curIdx - 1 + FACE_ORDER.length) % FACE_ORDER.length;
      const nextFace = FACE_ORDER[nextIdx];
      applyTheme({ clock_face: nextFace });
      showFaceToast(nextFace);
      showHudChrome();
      if (ws && ws.readyState === WebSocket.OPEN && clientTier === "wired") {
        ws.send(JSON.stringify({ type: "set_theme", theme: { clock_face: nextFace } }));
      }
    }, { passive: true });
  }

  function applyCapabilities(msg) {
    clientTier = msg.tier || "wired";
    canControlMonitor = Boolean(msg.capabilities && msg.capabilities.monitor_ddc);
    canTrackpad = Boolean(msg.capabilities && msg.capabilities.trackpad);
    if (msg.host) {
      applyHostInfo(msg.host);
    }
    if (msg.theme) {
      applyTheme(msg.theme);
    }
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
    wsConnected = true;
    wsDisconnectedAt = 0;
    macAwakeFlag = true;
    if (offlineSleepTimer) {
      clearTimeout(offlineSleepTimer);
      offlineSleepTimer = null;
    }
    if (isDeckMode && window.OrbisNative && typeof window.OrbisNative.setKeepScreenOn === "function") {
      window.OrbisNative.setKeepScreenOn(true);
    }
    notifyNativeHostOnline();
    if (offlineFallbackActive) {
      offlineFallbackActive = false;
      applyThemeVisuals();
    }
    const tag = document.getElementById("hud-standalone-tag");
    if (tag) tag.classList.add("hidden");
    applyHostInfo(currentHost);
    setWsStatus(clientTier === "lan" ? "WIFI LIVE" : "USB LIVE", true);
    refreshHudFaultAlert();
  }

  function onDisconnected() {
    const wasConnected = wsConnected;
    wsConnected = false;
    // Never reset wsDisconnectedAt on repeated 3s failed reconnect retries
    if (wasConnected || !wsDisconnectedAt) {
      wsDisconnectedAt = Date.now();
    }
    notifyNativeHostOnline();
    setWsStatus("HOST OFFLINE", false);
    const osPill = document.getElementById("host-os-pill");
    if (osPill) osPill.classList.add("hidden");
    refreshHudFaultAlert();
    checkOfflineTelemetryFallback();
    if (isDeckMode && !offlineSleepTimer) {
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
    const token = new URLSearchParams(location.search).get("token");
    const roleParam = `role=${isDeckMode ? "deck" : "hud"}`;
    const wsQuery = token ? `?token=${encodeURIComponent(token)}&${roleParam}` : `?${roleParam}`;
    let url = "";
    if (location.protocol === "file:") {
      let baseWs = "ws://127.0.0.1:8765/ws";
      if (window.OrbisNative && typeof window.OrbisNative.getBridgeWsUrl === "function") {
        try {
          const nativeUrl = String(window.OrbisNative.getBridgeWsUrl() || "").trim();
          if (nativeUrl) baseWs = nativeUrl;
        } catch (_) {}
      }
      url = baseWs.indexOf("?") >= 0 ? baseWs : `${baseWs}${wsQuery}`;
    } else {
      const proto = location.protocol === "https:" ? "wss:" : "ws:";
      url = `${proto}//${location.host}/ws${wsQuery}`;
    }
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
        else if (msg.type === "theme_update") applyTheme(msg.theme);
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

    let touchMode = "none";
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
    const monPage = document.querySelector(".page-monitor");
    if (monPage) {
      monPage.classList.toggle("hidden", isDeckMode);
    }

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
    initModeAndButtons();
    const saved = loadSavedPrefs();
    if (saved) {
      currentTheme = Object.assign({}, currentTheme, saved);
    }
    if (window.OrbisBurnIn && typeof window.OrbisBurnIn.init === "function") {
      window.OrbisBurnIn.init(!isDeckMode);
    }
    applyTheme(currentTheme, true);
    initPager();
    initHudQuickControls();
    initVerticalFaceSwipe();
    initTrackpad();
    updateClock();
    updateNativeSensorStatus();
    setInterval(updateClock, 1000);
    setInterval(updateNativeSensorStatus, 1000);
    setInterval(updateLocalDeckBattery, 10000);
    connectWS();
  });
})();
