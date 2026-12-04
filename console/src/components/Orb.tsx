import { useEffect, useRef } from "react";
import { audioLevels } from "../agent";
import {
  PARTICLE_COUNT,
  PARTICLE_FRAGMENT_SHADER,
  PARTICLE_VERTEX_SHADER,
  STAGE_FRAGMENT_SHADER,
  STAGE_VERTEX_SHADER,
  advanceRotation,
  buildFibonacciSphere,
  clamp,
  createShaderProgram,
  lerp,
  randomUnitVec3,
  ringDoublePulse,
  speechEnvelope,
  type Mat3,
  type OrbState,
  type OrbTheme,
  type Vec3,
} from "./orbShaders";

export type { OrbState, OrbTheme } from "./orbShaders";
export type Speaker = "agent" | "caller" | null;

type SimState = {
  darkBlend: number;
  wRing: number;
  wAgent: number;
  wListen: number;
  wCaller: number;
  wProcess: number;
  wEnded: number;
  level: number;
  ringBeat: number;
  outPhase: number;
  inPhase: number;
  scanPhase: number;
  rotMat: Mat3;
  omega: Vec3;
  targetOmega: Vec3;
  nextWanderAt: number;
  pointer: { x: number; y: number; tx: number; ty: number };
};

function createSimState(initialTheme: OrbTheme, initialState: OrbState): SimState {
  return {
    darkBlend: initialTheme === "dark" ? 1 : 0,
    wRing: initialState === "ring" ? 1 : 0,
    wAgent: initialState === "agent" ? 1 : 0,
    wListen: initialState === "listening" ? 1 : 0,
    wCaller: initialState === "caller" ? 1 : 0,
    wProcess: initialState === "processing" ? 1 : 0,
    wEnded: initialState === "ended" ? 1 : 0,
    level: 0.2,
    ringBeat: 0,
    outPhase: 0,
    inPhase: 0,
    scanPhase: 0,
    rotMat: [
      [1, 0, 0],
      [0, 1, 0],
      [0, 0, 1],
    ],
    omega: { x: 0.11, y: 0.22, z: -0.07 },
    targetOmega: { x: 0.11, y: 0.22, z: -0.07 },
    nextWanderAt: 0,
    pointer: { x: 0.08, y: -0.05, tx: 0.08, ty: -0.05 },
  };
}

function stepSimState(
  sim: SimState,
  state: OrbState,
  theme: OrbTheme,
  pulse: number,
  t: number,
  dt: number,
  still: boolean,
  liveAudio: boolean,
) {
  const sRate = still ? 1 : 1 - Math.exp(-dt * 8.0);
  sim.wRing = lerp(sim.wRing, state === "ring" ? 1 : 0, sRate);
  sim.wAgent = lerp(sim.wAgent, state === "agent" ? 1 : 0, sRate);
  sim.wListen = lerp(sim.wListen, state === "listening" ? 1 : 0, sRate);
  sim.wCaller = lerp(sim.wCaller, state === "caller" ? 1 : 0, sRate);
  sim.wProcess = lerp(sim.wProcess, state === "processing" ? 1 : 0, sRate);
  sim.wEnded = lerp(sim.wEnded, state === "ended" ? 1 : 0, sRate);

  const sum = sim.wRing + sim.wAgent + sim.wListen + sim.wCaller + sim.wProcess + sim.wEnded || 1;
  const nRing = sim.wRing / sum;
  const nAgent = sim.wAgent / sum;
  const nListen = sim.wListen / sum;
  const nCaller = sim.wCaller / sum;
  const nProcess = sim.wProcess / sum;
  const nEnded = sim.wEnded / sum;

  let targetLevel = speechEnvelope(t, state);
  if (liveAudio && (state === "agent" || state === "caller")) {
    const levels = audioLevels();
    const real = state === "agent" ? levels.agent : levels.mic;
    if (real > 0.01) targetLevel = clamp(0.18 + real * 0.82);
  }

  sim.darkBlend = lerp(sim.darkBlend, theme === "dark" ? 1 : 0, still ? 1 : 1 - Math.exp(-dt * 7));
  sim.level = still ? 0.25 : lerp(sim.level, targetLevel, 1 - Math.exp(-dt * 12));
  sim.ringBeat = still ? 0 : ringDoublePulse(t);
  sim.pointer.x += (sim.pointer.tx - sim.pointer.x) * (still ? 1 : 0.08);
  sim.pointer.y += (sim.pointer.ty - sim.pointer.y) * (still ? 1 : 0.08);

  if (!still) {
    sim.outPhase += dt * (2.8 + 4.4 * sim.level * nAgent);
    sim.inPhase += dt * (2.6 + 4.0 * sim.level * nCaller);
    sim.scanPhase += dt * (2.2 + 2.2 * nProcess);

    if (t >= sim.nextWanderAt) {
      const ax = randomUnitVec3();
      const speed = 0.14 + Math.random() * 0.3;
      sim.targetOmega = { x: ax.x * speed, y: ax.y * speed, z: ax.z * speed };
      sim.nextWanderAt = t + 1.8 + Math.random() * 2.4;
    }
    const damp = 1 - Math.exp(-dt * 1.3);
    sim.omega.x = lerp(sim.omega.x, sim.targetOmega.x, damp);
    sim.omega.y = lerp(sim.omega.y, sim.targetOmega.y, damp);
    sim.omega.z = lerp(sim.omega.z, sim.targetOmega.z, damp);

    const spin =
      nRing * 0.38 +
      nAgent * (0.75 + 0.95 * sim.level) +
      nListen * 0.22 +
      nCaller * (0.65 + 0.85 * sim.level) +
      nProcess * 2.4 +
      nEnded * 0.12;
    sim.rotMat = advanceRotation(
      sim.rotMat,
      sim.omega.x * spin,
      sim.omega.y * spin,
      sim.omega.z * spin,
      dt,
    );
  }

  return { nRing, nAgent, nListen, nCaller, nProcess, nEnded, pulse };
}

type OrbMetrics = {
  wCss: number;
  hCss: number;
  cxCss: number;
  cyCss: number;
  rCss: number;
};

function measureOrbMetrics(canvas: HTMLCanvasElement, slot: HTMLElement): OrbMetrics {
  const rect = canvas.getBoundingClientRect();
  const sRect = slot.getBoundingClientRect();
  const wCss = Math.max(1, rect.width);
  const hCss = Math.max(1, rect.height);
  const cxCss = sRect.width > 0 ? sRect.left - rect.left + sRect.width / 2 : wCss / 2;
  const cyCss = sRect.height > 0 ? sRect.top - rect.top + sRect.height / 2 : hCss * 0.42;
  const rCss =
    sRect.width > 0 && sRect.height > 0
      ? Math.min(sRect.width, sRect.height) * 0.44
      : Math.min(wCss, hCss) * 0.22;
  return { wCss, hCss, cxCss, cyCss, rCss };
}

/** Canvas2D fallback when WebGL is unavailable: draws a uniform 950-dot Fibonacci sphere. */
function drawFallback2D(
  ctx: CanvasRenderingContext2D,
  pts: { dirs: Float32Array; biases: Float32Array },
  count: number,
  sim: SimState,
  weights: ReturnType<typeof stepSimState>,
  m: OrbMetrics,
  t: number,
  dpr: number,
) {
  const { wCss, hCss, cxCss, cyCss, rCss } = m;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  const isDark = sim.darkBlend > 0.5;
  const bg = ctx.createLinearGradient(0, 0, wCss, hCss);
  if (isDark) {
    bg.addColorStop(0, "#040509");
    bg.addColorStop(0.5, "#08122b");
    bg.addColorStop(1, "#120a26");
  } else {
    bg.addColorStop(0, "#fcfdff");
    bg.addColorStop(0.5, "#dceaff");
    bg.addColorStop(1, "#e6dcff");
  }
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, wCss, hCss);

  const projected: { sx: number; sy: number; z: number; grad: number; glow: number; bias: number }[] = [];
  const scaleMod =
    1 +
    weights.nRing * sim.ringBeat * 0.04 +
    weights.nAgent * (0.04 + sim.level * 0.08) -
    weights.nListen * 0.025 -
    weights.nCaller * sim.level * 0.03 -
    weights.nProcess * 0.11 -
    weights.nEnded * 0.08 +
    weights.pulse * 0.032;

  for (let i = 0; i < count; i++) {
    const bx = pts.dirs[i * 3];
    const by = pts.dirs[i * 3 + 1];
    const bz = pts.dirs[i * 3 + 2];
    const rx = sim.rotMat[0][0] * bx + sim.rotMat[0][1] * by + sim.rotMat[0][2] * bz;
    const ry = sim.rotMat[1][0] * bx + sim.rotMat[1][1] * by + sim.rotMat[1][2] * bz;
    const rz = sim.rotMat[2][0] * bx + sim.rotMat[2][1] * by + sim.rotMat[2][2] * bz;
    const persp = 3.2 / (3.2 - rz);
    const grad = clamp(
      0.5 + 0.25 * Math.sin(rx * 2.2 + ry * 1.8 + t * 0.42) + 0.2 * Math.cos(ry * 2.4 - rz * 2.1),
    );
    projected.push({
      sx: cxCss + rx * rCss * scaleMod * persp,
      sy: cyCss - ry * rCss * scaleMod * persp,
      z: rz,
      grad,
      glow: weights.nProcess > 0.5 ? Math.exp(-Math.pow(ry - Math.sin(sim.scanPhase) * 0.8, 2) * 10) : 0,
      bias: pts.biases[i],
    });
  }
  projected.sort((a, b) => a.z - b.z);

  for (const pt of projected) {
    const depth = clamp((pt.z + 1.1) / 2.2);
    const alpha = (0.25 + 0.75 * Math.pow(depth, 1.15)) * (1 - 0.55 * weights.nEnded) * (1 - 0.2 * weights.nListen);
    const r = Math.round(lerp(isDark ? 48 : 28, isDark ? 192 : 168, pt.grad * (0.5 + 0.5 * weights.nCaller)));
    const g = Math.round(lerp(isDark ? 148 : 96, isDark ? 118 : 82, pt.grad * (1 - 0.35 * weights.nAgent)));
    const b = Math.round(lerp(isDark ? 250 : 230, isDark ? 248 : 232, pt.grad));
    ctx.fillStyle = `rgba(${r},${g},${b},${alpha.toFixed(3)})`;
    ctx.beginPath();
    ctx.arc(pt.sx, pt.sy, (0.9 + 1.1 * depth + 0.6 * pt.glow) * (0.85 + 0.3 * pt.bias), 0, Math.PI * 2);
    ctx.fill();
  }
}

/**
 * Full-stage Gemini 3D voice orb: renders a dynamic White/Black + Blue/Purple gradient backdrop
 * and a 7,000-dot uniform Fibonacci sphere centered on `.orb-slot` with distinct choreography
 * for ringing, agent talking, caller talking, processing, and call ended.
 */
export function Orb({
  state,
  theme = "dark",
  liveAudio = false,
}: {
  state: OrbState;
  theme?: OrbTheme;
  liveAudio?: boolean;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const slotRef = useRef<HTMLDivElement>(null);
  const propsRef = useRef({ state, theme, liveAudio });
  const pulseRef = useRef(0);
  const redrawRef = useRef<() => void>(() => {});

  useEffect(() => {
    propsRef.current = { state, theme, liveAudio };
    redrawRef.current();
  }, [state, theme, liveAudio]);

  useEffect(() => {
    const canvas = canvasRef.current;
    const slot = slotRef.current;
    if (!canvas || !slot) return;

    const motionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
    let still = motionQuery.matches;

    const sim = createSimState(propsRef.current.theme, propsRef.current.state);

    const onPointerMove = (e: PointerEvent) => {
      const sRect = slot.getBoundingClientRect();
      const cx = sRect.left + sRect.width / 2;
      const cy = sRect.top + sRect.height / 2;
      sim.pointer.tx = clamp((e.clientX - cx) / (window.innerWidth / 2), -1, 1);
      sim.pointer.ty = clamp((cy - e.clientY) / (window.innerHeight / 2), -1, 1);
    };
    window.addEventListener("pointermove", onPointerMove);

    let frame = 0;
    let lastMs = performance.now();
    let lost = false;

    const gl = canvas.getContext("webgl", { alpha: false, antialias: true });
    const stageProg = gl ? createShaderProgram(gl, STAGE_VERTEX_SHADER, STAGE_FRAGMENT_SHADER) : null;
    const ptProg = gl ? createShaderProgram(gl, PARTICLE_VERTEX_SHADER, PARTICLE_FRAGMENT_SHADER) : null;

    if (gl && stageProg && ptProg) {
      const quadBuf = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, quadBuf);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);

      const { dirs, biases } = buildFibonacciSphere(PARTICLE_COUNT);
      const dirBuf = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, dirBuf);
      gl.bufferData(gl.ARRAY_BUFFER, dirs, gl.STATIC_DRAW);

      const biasBuf = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, biasBuf);
      gl.bufferData(gl.ARRAY_BUFFER, biases, gl.STATIC_DRAW);

      const uStage = {
        uRes: gl.getUniformLocation(stageProg, "uRes"),
        uTime: gl.getUniformLocation(stageProg, "uTime"),
        uEnergy: gl.getUniformLocation(stageProg, "uEnergy"),
        uRing: gl.getUniformLocation(stageProg, "uRing"),
        uAgent: gl.getUniformLocation(stageProg, "uAgent"),
        uListen: gl.getUniformLocation(stageProg, "uListen"),
        uCaller: gl.getUniformLocation(stageProg, "uCaller"),
        uProcess: gl.getUniformLocation(stageProg, "uProcess"),
        uEnded: gl.getUniformLocation(stageProg, "uEnded"),
        uRingBeat: gl.getUniformLocation(stageProg, "uRingBeat"),
        uDark: gl.getUniformLocation(stageProg, "uDark"),
        uPulse: gl.getUniformLocation(stageProg, "uPulse"),
      };

      const uPt = {
        uOrbCenter: gl.getUniformLocation(ptProg, "uOrbCenter"),
        uOrbScale: gl.getUniformLocation(ptProg, "uOrbScale"),
        uTime: gl.getUniformLocation(ptProg, "uTime"),
        uEnergy: gl.getUniformLocation(ptProg, "uEnergy"),
        uRing: gl.getUniformLocation(ptProg, "uRing"),
        uAgent: gl.getUniformLocation(ptProg, "uAgent"),
        uListen: gl.getUniformLocation(ptProg, "uListen"),
        uCaller: gl.getUniformLocation(ptProg, "uCaller"),
        uProcess: gl.getUniformLocation(ptProg, "uProcess"),
        uEnded: gl.getUniformLocation(ptProg, "uEnded"),
        uRingBeat: gl.getUniformLocation(ptProg, "uRingBeat"),
        uPulse: gl.getUniformLocation(ptProg, "uPulse"),
        uDark: gl.getUniformLocation(ptProg, "uDark"),
        uPointer: gl.getUniformLocation(ptProg, "uPointer"),
        uRotMat: gl.getUniformLocation(ptProg, "uRotMat"),
        uOutPhase: gl.getUniformLocation(ptProg, "uOutPhase"),
        uInPhase: gl.getUniformLocation(ptProg, "uInPhase"),
        uScanPhase: gl.getUniformLocation(ptProg, "uScanPhase"),
        uDpr: gl.getUniformLocation(ptProg, "uDpr"),
        uZMin: gl.getUniformLocation(ptProg, "uZMin"),
        uZMax: gl.getUniformLocation(ptProg, "uZMax"),
      };

      const aPosLoc = gl.getAttribLocation(stageProg, "aPos");
      const aDirLoc = gl.getAttribLocation(ptProg, "aDir");
      const aBiasLoc = gl.getAttribLocation(ptProg, "aSizeBias");
      const mat3Col = new Float32Array(9);

      const drawBand = (zMin: number, zMax: number) => {
        gl.uniform1f(uPt.uZMin, zMin);
        gl.uniform1f(uPt.uZMax, zMax);
        gl.drawArrays(gl.POINTS, 0, PARTICLE_COUNT);
      };

      const renderGL = (nowMs: number) => {
        if (lost) return;
        if (document.hidden && !still) return;
        const dt = Math.min(0.05, Math.max(0.001, (nowMs - lastMs) / 1000));
        lastMs = nowMs;
        const t = still ? 0 : nowMs / 1000;
        pulseRef.current *= Math.pow(0.06, dt);

        const { state: st, theme: th, liveAudio: live } = propsRef.current;
        const w = stepSimState(sim, st, th, still ? 0 : pulseRef.current, t, dt, still, live);

        const m = measureOrbMetrics(canvas, slot);
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        const pw = Math.max(1, Math.round(m.wCss * dpr));
        const ph = Math.max(1, Math.round(m.hCss * dpr));
        if (canvas.width !== pw || canvas.height !== ph) {
          canvas.width = pw;
          canvas.height = ph;
        }

        const centerNdcX = (m.cxCss / m.wCss) * 2 - 1;
        const centerNdcY = 1 - (m.cyCss / m.hCss) * 2;
        const scaleX = (m.rCss * 2) / m.wCss;
        const scaleY = (m.rCss * 2) / m.hCss;

        gl.viewport(0, 0, pw, ph);
        gl.enable(gl.BLEND);
        gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);

        // Pass 0: Full-bleed Gemini gradient backdrop
        gl.useProgram(stageProg);
        gl.bindBuffer(gl.ARRAY_BUFFER, quadBuf);
        gl.enableVertexAttribArray(aPosLoc);
        gl.vertexAttribPointer(aPosLoc, 2, gl.FLOAT, false, 0, 0);
        gl.uniform2f(uStage.uRes, pw, ph);
        gl.uniform1f(uStage.uTime, t);
        gl.uniform1f(uStage.uEnergy, sim.level);
        gl.uniform1f(uStage.uRing, w.nRing);
        gl.uniform1f(uStage.uAgent, w.nAgent);
        gl.uniform1f(uStage.uListen, w.nListen);
        gl.uniform1f(uStage.uCaller, w.nCaller);
        gl.uniform1f(uStage.uProcess, w.nProcess);
        gl.uniform1f(uStage.uEnded, w.nEnded);
        gl.uniform1f(uStage.uRingBeat, sim.ringBeat);
        gl.uniform1f(uStage.uDark, sim.darkBlend);
        gl.uniform1f(uStage.uPulse, w.pulse);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
        gl.disableVertexAttribArray(aPosLoc);

        // Pass 1: 7,000 uniform Fibonacci sphere dots in 2 depth hemispheres
        mat3Col[0] = sim.rotMat[0][0];
        mat3Col[1] = sim.rotMat[1][0];
        mat3Col[2] = sim.rotMat[2][0];
        mat3Col[3] = sim.rotMat[0][1];
        mat3Col[4] = sim.rotMat[1][1];
        mat3Col[5] = sim.rotMat[2][1];
        mat3Col[6] = sim.rotMat[0][2];
        mat3Col[7] = sim.rotMat[1][2];
        mat3Col[8] = sim.rotMat[2][2];
        gl.useProgram(ptProg);
        gl.bindBuffer(gl.ARRAY_BUFFER, dirBuf);
        gl.enableVertexAttribArray(aDirLoc);
        gl.vertexAttribPointer(aDirLoc, 3, gl.FLOAT, false, 0, 0);
        gl.bindBuffer(gl.ARRAY_BUFFER, biasBuf);
        gl.enableVertexAttribArray(aBiasLoc);
        gl.vertexAttribPointer(aBiasLoc, 1, gl.FLOAT, false, 0, 0);

        gl.uniform2f(uPt.uOrbCenter, centerNdcX, centerNdcY);
        gl.uniform2f(uPt.uOrbScale, scaleX, scaleY);
        gl.uniform1f(uPt.uTime, t);
        gl.uniform1f(uPt.uEnergy, sim.level);
        gl.uniform1f(uPt.uRing, w.nRing);
        gl.uniform1f(uPt.uAgent, w.nAgent);
        gl.uniform1f(uPt.uListen, w.nListen);
        gl.uniform1f(uPt.uCaller, w.nCaller);
        gl.uniform1f(uPt.uProcess, w.nProcess);
        gl.uniform1f(uPt.uEnded, w.nEnded);
        gl.uniform1f(uPt.uRingBeat, sim.ringBeat);
        gl.uniform1f(uPt.uPulse, w.pulse);
        gl.uniform1f(uPt.uDark, sim.darkBlend);
        gl.uniform2f(uPt.uPointer, sim.pointer.x, sim.pointer.y);
        gl.uniformMatrix3fv(uPt.uRotMat, false, mat3Col);
        gl.uniform1f(uPt.uOutPhase, sim.outPhase);
        gl.uniform1f(uPt.uInPhase, sim.inPhase);
        gl.uniform1f(uPt.uScanPhase, sim.scanPhase);
        gl.uniform1f(uPt.uDpr, dpr);

        drawBand(-5.0, 0.0);
        drawBand(0.0, 5.0);
        gl.disableVertexAttribArray(aDirLoc);
        gl.disableVertexAttribArray(aBiasLoc);

        if (!still) frame = requestAnimationFrame(renderGL);
      };

      const onLost = (e: Event) => {
        e.preventDefault();
        lost = true;
        cancelAnimationFrame(frame);
      };
      const onMotionChange = (e: MediaQueryListEvent) => {
        still = e.matches;
        cancelAnimationFrame(frame);
        frame = requestAnimationFrame(renderGL);
      };
      const onVisibility = () => {
        if (!document.hidden && !still && !lost) {
          lastMs = performance.now();
          cancelAnimationFrame(frame);
          frame = requestAnimationFrame(renderGL);
        }
      };
      const ro = new ResizeObserver(() => {
        if (still) renderGL(performance.now());
      });
      redrawRef.current = () => {
        if (still && !lost) renderGL(performance.now());
      };
      ro.observe(canvas);
      ro.observe(slot);
      canvas.addEventListener("webglcontextlost", onLost);
      motionQuery.addEventListener("change", onMotionChange);
      document.addEventListener("visibilitychange", onVisibility);
      frame = requestAnimationFrame(renderGL);

      return () => {
        cancelAnimationFrame(frame);
        ro.disconnect();
        window.removeEventListener("pointermove", onPointerMove);
        canvas.removeEventListener("webglcontextlost", onLost);
        motionQuery.removeEventListener("change", onMotionChange);
        document.removeEventListener("visibilitychange", onVisibility);
        gl.deleteBuffer(quadBuf);
        gl.deleteBuffer(dirBuf);
        gl.deleteBuffer(biasBuf);
        gl.deleteProgram(stageProg);
        gl.deleteProgram(ptProg);
      };
    }

    // Canvas2D fallback when WebGL context is unavailable
    const ctx = canvas.getContext("2d");
    if (!ctx) {
      window.removeEventListener("pointermove", onPointerMove);
      return;
    }
    const fallbackCount = 950;
    const fallbackPts = buildFibonacciSphere(fallbackCount);
    const render2D = (nowMs: number) => {
      if (document.hidden && !still) return;
      const dt = Math.min(0.05, Math.max(0.001, (nowMs - lastMs) / 1000));
      lastMs = nowMs;
      const t = still ? 0 : nowMs / 1000;
      pulseRef.current *= Math.pow(0.06, dt);
      const { state: st, theme: th, liveAudio: live } = propsRef.current;
      const w = stepSimState(sim, st, th, still ? 0 : pulseRef.current, t, dt, still, live);
      const m = measureOrbMetrics(canvas, slot);
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const pw = Math.max(1, Math.round(m.wCss * dpr));
      const ph = Math.max(1, Math.round(m.hCss * dpr));
      if (canvas.width !== pw || canvas.height !== ph) {
        canvas.width = pw;
        canvas.height = ph;
      }
      drawFallback2D(ctx, fallbackPts, fallbackCount, sim, w, m, t, dpr);
      if (!still) frame = requestAnimationFrame(render2D);
    };
    const onMotionChange = (e: MediaQueryListEvent) => {
      still = e.matches;
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(render2D);
    };
    const onVisibility = () => {
      if (!document.hidden && !still) {
        lastMs = performance.now();
        cancelAnimationFrame(frame);
        frame = requestAnimationFrame(render2D);
      }
    };
    redrawRef.current = () => {
      if (still) render2D(performance.now());
    };
    motionQuery.addEventListener("change", onMotionChange);
    document.addEventListener("visibilitychange", onVisibility);
    frame = requestAnimationFrame(render2D);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("pointermove", onPointerMove);
      motionQuery.removeEventListener("change", onMotionChange);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, []);

  const triggerPulse = () => {
    pulseRef.current = 1;
  };

  return (
    <>
      <canvas
        className="orb-stage-canvas"
        ref={canvasRef}
        aria-hidden="true"
        onPointerDown={triggerPulse}
      />
      <div className="orb-slot" ref={slotRef} aria-hidden="true" onPointerDown={triggerPulse} />
    </>
  );
}
