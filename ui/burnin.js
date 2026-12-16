/* Orbis AMOLED Burn-In Protection Engine
 * - 60s subtle pixel drift (±8px) so glyphs never stay on identical subpixels
 * - 30m automatic column mirroring to balance cumulative OLED wear
 * - Instant pure-#000000 blackout overlay for camera calls / zero glare
 */

(function () {
  const DRIFT_MS = 60 * 1000;
  const MIRROR_MS = 30 * 60 * 1000;
  const MAX_PX = 8;

  // Deterministic low-discrepancy orbit around (0, 0)
  const OFFSETS = [
    [0, 0], [4, -3], [8, 0], [5, 5], [0, 7],
    [-5, 5], [-8, 0], [-4, -4], [0, -7], [4, 3],
    [-3, 6], [-6, -2], [3, -6], [6, 2]
  ];

  let step = 0;

  function initBurnInProtection() {
    const stage = document.getElementById("burnin-stage");
    const grid = document.getElementById("layout-grid");
    const overlay = document.getElementById("blackout-overlay");
    const blackoutBtn = document.getElementById("btn-blackout");

    if (stage) {
      setInterval(() => {
        step = (step + 1) % OFFSETS.length;
        const [dx, dy] = OFFSETS[step];
        const cx = Math.max(-MAX_PX, Math.min(MAX_PX, dx));
        const cy = Math.max(-MAX_PX, Math.min(MAX_PX, dy));
        stage.style.transform = `translate3d(${cx}px, ${cy}px, 0)`;
      }, DRIFT_MS);
    }

    if (grid) {
      setInterval(() => {
        grid.classList.toggle("mirrored");
      }, MIRROR_MS);
    }

    if (overlay && blackoutBtn) {
      let savedBrightness = 0.06;
      blackoutBtn.addEventListener("click", () => {
        if (window.OrbisNative?.getBrightness) {
          savedBrightness = window.OrbisNative.getBrightness() || 0.06;
        }
        window.OrbisNative?.setBrightness?.(0.01);
        overlay.classList.remove("hidden");
      });
      overlay.addEventListener("click", () => {
        overlay.classList.add("hidden");
        window.OrbisNative?.setBrightness?.(savedBrightness);
      });
    }
  }

  window.OrbisBurnIn = { init: initBurnInProtection };
})();
