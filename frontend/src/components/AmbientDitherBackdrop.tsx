import { useEffect, useRef } from "react";

// Canonical 8x8 ordered Bayer threshold matrix (crt-retrowave-ui)
const BAYER_8X8 = [
  [0, 32, 8, 40, 2, 34, 10, 42],
  [48, 16, 56, 24, 50, 18, 58, 26],
  [12, 44, 4, 36, 14, 46, 6, 38],
  [60, 28, 52, 20, 62, 30, 54, 22],
  [3, 35, 11, 43, 1, 33, 9, 41],
  [51, 19, 59, 27, 49, 17, 57, 25],
  [15, 47, 7, 39, 13, 45, 5, 37],
  [63, 31, 55, 23, 61, 29, 53, 21],
];

function hash3(ix: number, iy: number, iz: number): number {
  let n = (ix * 374761393 + iy * 668265263 + iz * 2147483647) | 0;
  n = (n ^ (n >>> 13)) * 1274126177;
  return ((n ^ (n >>> 16)) >>> 0) / 4294967295;
}

function smooth(t: number): number {
  return t * t * (3 - 2 * t);
}

function lerp(a: number, b: number, t: number): number {
  return a + (b - a) * t;
}

function valueNoise3(x: number, y: number, z: number): number {
  const ix = Math.floor(x);
  const iy = Math.floor(y);
  const iz = Math.floor(z);
  const fx = smooth(x - ix);
  const fy = smooth(y - iy);
  const fz = smooth(z - iz);

  const c000 = hash3(ix, iy, iz);
  const c100 = hash3(ix + 1, iy, iz);
  const c010 = hash3(ix, iy + 1, iz);
  const c110 = hash3(ix + 1, iy + 1, iz);
  const c001 = hash3(ix, iy, iz + 1);
  const c101 = hash3(ix + 1, iy, iz + 1);
  const c011 = hash3(ix, iy + 1, iz + 1);
  const c111 = hash3(ix + 1, iy + 1, iz + 1);

  return lerp(
    lerp(lerp(c000, c100, fx), lerp(c010, c110, fx), fy),
    lerp(lerp(c001, c101, fx), lerp(c011, c111, fx), fy),
    fz
  );
}

function fbm3(x: number, y: number, z: number): number {
  let amp = 0.56;
  let freq = 1.0;
  let total = 0;
  let norm = 0;
  for (let i = 0; i < 3; i++) {
    total += amp * valueNoise3(x * freq, y * freq, z * freq);
    norm += amp;
    amp *= 0.48;
    freq *= 2.0;
  }
  return total / norm;
}

/**
 * Mega-subtle 60-frame seamless looping 8x8 ordered Bayer dither backdrop.
 * Pauses cleanly when hidden or when prefers-reduced-motion is enabled.
 */
export function AmbientDitherBackdrop() {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const CELL = 3; // 3x3 CSS pixel ordered Bayer cells
    let cols = 0;
    let rows = 0;
    let img: ImageData | null = null;
    let rafId = 0;
    let frame = 0;
    let lastDrawMs = 0;

    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

    const resize = () => {
      cols = Math.max(64, Math.ceil(window.innerWidth / CELL));
      rows = Math.max(48, Math.ceil(window.innerHeight / CELL));
      canvas.width = cols;
      canvas.height = rows;
      img = ctx.createImageData(cols, rows);
    };

    const drawFrame = (f: number) => {
      if (!img) return;
      const data = img.data;
      const angle = (2 * Math.PI * (f % 60)) / 60;
      const cz = 1.5 + 0.42 * Math.cos(angle);
      const cwOff = 0.42 * Math.sin(angle);

      for (let y = 0; y < rows; y++) {
        const ny = (y / rows) * 3.1;
        const bRow = BAYER_8X8[y & 7];
        for (let x = 0; x < cols; x++) {
          const nx = (x / cols) * 4.4 + cwOff * 0.25;
          const field = fbm3(nx, ny, cz);
          // Restrained density band (~4% to ~52% coverage across gentle hills)
          const density = Math.max(0, Math.min(0.68, (field - 0.34) * 1.45));
          const thr = (bRow[x & 7] + 0.5) / 64.0;
          const lit = density > thr;
          const idx = (y * cols + x) * 4;
          if (lit) {
            // #12151a — mega-subtle ~4.5% luminance lift above #060708
            data[idx] = 18;
            data[idx + 1] = 21;
            data[idx + 2] = 26;
          } else {
            data[idx] = 6;
            data[idx + 1] = 7;
            data[idx + 2] = 8;
          }
          data[idx + 3] = 255;
        }
      }
      ctx.putImageData(img, 0, 0);
    };

    const tick = (now: number) => {
      if (!document.hidden && !reducedMotion.matches) {
        if (now - lastDrawMs >= 90) {
          // ~11 fps -> calm 5.5s seamless 60-frame ambient breath
          lastDrawMs = now;
          drawFrame(frame);
          frame = (frame + 1) % 60;
        }
        rafId = window.requestAnimationFrame(tick);
      }
    };

    const startOrStop = () => {
      window.cancelAnimationFrame(rafId);
      drawFrame(frame);
      if (!document.hidden && !reducedMotion.matches) {
        rafId = window.requestAnimationFrame(tick);
      }
    };

    resize();
    startOrStop();

    const onResize = () => {
      resize();
      drawFrame(frame);
    };
    window.addEventListener("resize", onResize);
    document.addEventListener("visibilitychange", startOrStop);
    reducedMotion.addEventListener("change", startOrStop);

    return () => {
      window.cancelAnimationFrame(rafId);
      window.removeEventListener("resize", onResize);
      document.removeEventListener("visibilitychange", startOrStop);
      reducedMotion.removeEventListener("change", startOrStop);
    };
  }, []);

  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      style={{
        position: "fixed",
        inset: 0,
        width: "100vw",
        height: "100vh",
        zIndex: 0,
        pointerEvents: "none",
        imageRendering: "pixelated",
      }}
    />
  );
}
