/* Orbis AMOLED Burn-In Protection Engine (v0.2)
 * - 60s subtle pixel drift (±6px) staying strictly within the 54px punch-hole safe zone
 * - 30m automatic left/right layout mirror to balance OLED subpixel wear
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

  function initBurnInProtection() {
    const stage = document.getElementById("burnin-stage");
    const grid = document.getElementById("layout-grid");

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
  }

  window.OrbisBurnIn = { init: initBurnInProtection };
})();
