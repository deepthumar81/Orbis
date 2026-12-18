/* Orbis AMOLED Burn-In Protection Engine (v0.6)
 * - 60s subtle pixel drift (±6px) inside the 54px punch-hole safe zone
 * - 30m automatic left/right layout mirroring across .duo-grid containers
 * - PenTile-safe 2x2 physical-pixel alternating ("Chessboard") duty-cycle dimming
 *   with 60s phase inversion so adjacent RGB/diamond subpixels age evenly (~50% duty cycle)
 */

(function () {
  const DRIFT_MS = 60 * 1000;
  const MIRROR_MS = 30 * 60 * 1000;
  const MAX_PX = 6;

  const OFFSETS = [
    [0, 0], [3, -2], [6, 0], [4, 4], [0, 5],
    [-4, 4], [-6, 0], [-3, -3], [0, -5], [3, 2],
    [-2, 5], [-5, -1], [2, -5], [5, 1]
  ];

  let step = 0;
  let phaseFlip = false;
  let currentMeshMode = "off";
  let overlayEl = null;
  let initialized = false;
  let hudActive = false;

  function ensureOverlay() {
    if (overlayEl) return overlayEl;
    const el = document.createElement("div");
    el.id = "burnin-mesh-overlay";
    el.setAttribute("aria-hidden", "true");
    el.style.position = "fixed";
    el.style.inset = "0";
    el.style.pointerEvents = "none";
    el.style.zIndex = "9999";
    el.style.backgroundRepeat = "repeat";
    el.style.display = "none";
    document.body.appendChild(el);
    overlayEl = el;
    return el;
  }

  function buildChessboardTile(alpha) {
    const canvas = document.createElement("canvas");
    canvas.width = 4;
    canvas.height = 4;
    const ctx = canvas.getContext("2d");
    if (!ctx) return "";
    ctx.clearRect(0, 0, 4, 4);
    ctx.fillStyle = `rgba(0,0,0,${alpha})`;
    // 2x2 physical-pixel blocks cover PenTile diamond subpixel quads evenly without color tinting
    ctx.fillRect(0, 0, 2, 2);
    ctx.fillRect(2, 2, 2, 2);
    return canvas.toDataURL("image/png");
  }

  function applyMeshVisual() {
    const el = ensureOverlay();
    if (!hudActive || currentMeshMode === "off") {
      el.style.display = "none";
      return;
    }
    const alpha = currentMeshMode === "subtle" ? 0.45 : 0.94;
    const dpr = Math.max(1, window.devicePixelRatio || 1);
    const tileCss = (4 / dpr).toFixed(4);
    const shiftCss = phaseFlip ? (2 / dpr).toFixed(4) : "0";
    const uri = buildChessboardTile(alpha);
    if (!uri) {
      el.style.display = "none";
      return;
    }
    el.style.display = "block";
    el.style.backgroundImage = `url("${uri}")`;
    el.style.backgroundSize = `${tileCss}px ${tileCss}px`;
    el.style.backgroundPosition = `${shiftCss}px 0px`;
  }

  function setMeshMode(mode) {
    if (mode !== "chessboard" && mode !== "subtle" && mode !== "off") {
      currentMeshMode = "off";
    } else {
      currentMeshMode = mode;
    }
    applyMeshVisual();
  }

  function initBurnInProtection(isHudMode) {
    hudActive = Boolean(isHudMode);
    if (!hudActive) {
      setMeshMode("off");
      return;
    }
    if (initialized) {
      applyMeshVisual();
      return;
    }
    initialized = true;
    ensureOverlay();
    applyMeshVisual();

    const stage = document.getElementById("burnin-stage");
    setInterval(() => {
      step = (step + 1) % OFFSETS.length;
      phaseFlip = !phaseFlip;
      if (stage) {
        const pair = OFFSETS[step];
        const cx = Math.max(-MAX_PX, Math.min(MAX_PX, pair[0]));
        const cy = Math.max(-MAX_PX, Math.min(MAX_PX, pair[1]));
        stage.style.transform = `translate3d(${cx}px, ${cy}px, 0)`;
      }
      if (currentMeshMode !== "off") {
        const dpr = Math.max(1, window.devicePixelRatio || 1);
        const shiftCss = phaseFlip ? (2 / dpr).toFixed(4) : "0";
        ensureOverlay().style.backgroundPosition = `${shiftCss}px 0px`;
      }
    }, DRIFT_MS);

    setInterval(() => {
      document.querySelectorAll(".duo-grid").forEach((grid) => {
        grid.classList.toggle("mirrored");
      });
    }, MIRROR_MS);
  }

  window.OrbisBurnIn = {
    init: initBurnInProtection,
    setMeshMode: setMeshMode
  };
})();
