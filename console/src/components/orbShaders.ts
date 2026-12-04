/**
 * Shaders, Fibonacci sphere geometry, and 3D rotation utilities for the Gemini voice orb.
 */

export type OrbState = "ring" | "agent" | "listening" | "caller" | "processing" | "ended";
export type OrbTheme = "light" | "dark";
export type Mat3 = [
  [number, number, number],
  [number, number, number],
  [number, number, number],
];
export type Vec3 = { x: number; y: number; z: number };

export const PARTICLE_COUNT = 7000;
const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5));

export const STAGE_VERTEX_SHADER = `
  attribute vec2 aPos;
  void main() {
    gl_Position = vec4(aPos, 0.0, 1.0);
  }
`;

export const STAGE_FRAGMENT_SHADER = `
  precision highp float;
  uniform vec2 uRes;
  uniform float uTime;
  uniform float uEnergy;
  uniform float uRing;
  uniform float uAgent;
  uniform float uListen;
  uniform float uCaller;
  uniform float uProcess;
  uniform float uEnded;
  uniform float uRingBeat;
  uniform float uDark;
  uniform float uPulse;

  float hash2(vec2 p) {
    p = fract(p * vec2(123.34, 456.21));
    p += dot(p, p + 45.32);
    return fract(p.x * p.y);
  }

  float noise2(vec2 p) {
    vec2 i = floor(p);
    vec2 f = fract(p);
    f = f * f * (3.0 - 2.0 * f);
    return mix(
      mix(hash2(i), hash2(i + vec2(1.0, 0.0)), f.x),
      mix(hash2(i + vec2(0.0, 1.0)), hash2(i + vec2(1.0, 1.0)), f.x),
      f.y
    );
  }

  float fbm2(vec2 p) {
    float v = 0.0;
    float a = 0.5;
    mat2 m = mat2(0.8, 0.6, -0.6, 0.8);
    for (int i = 0; i < 3; i++) {
      v += a * noise2(p);
      p = m * p * 1.9 + vec2(3.1, 1.7);
      a *= 0.5;
    }
    return v / 0.875;
  }

  float dither(vec2 xy) {
    return (fract(sin(dot(xy, vec2(12.9898, 78.233))) * 43758.5453) - 0.5) / 255.0;
  }

  void main() {
    vec2 uv = (gl_FragCoord.xy - 0.5 * uRes) / min(uRes.x, uRes.y) * 2.0;
    float t = uTime * 0.14;
    vec2 q = uv * 0.68;

    float warp1 = fbm2(q + vec2(t * 0.55, -t * 0.35));
    float warp2 = fbm2(q * 1.15 - vec2(t * 0.40, t * 0.48) + vec2(warp1 * 0.85));
    float blueField = fbm2(q * 0.95 + vec2(warp1 * 0.95, warp2 * 0.65) + vec2(t * 0.32, 0.15));
    float purpleField = fbm2(q * 1.05 - vec2(warp2 * 0.85, warp1 * 0.75) + vec2(-0.2, t * 0.28));

    float blueMask = smoothstep(0.42, 0.70, blueField);
    float purpleMask = smoothstep(0.45, 0.72, purpleField);

    float blueWeight = uAgent * 1.12 + uListen * 0.42 + uCaller * 0.25 + uProcess * 0.50 + uRing * 0.72 + uEnded * 0.30;
    float purpleWeight = uAgent * 0.22 + uListen * 0.32 + uCaller * 1.18 + uProcess * 1.12 + uRing * 0.45 + uEnded * 0.25;
    float reactivity = (0.70 + 0.30 * (uAgent + uCaller + uProcess) + 0.14 * uEnergy + 0.10 * uRingBeat + 0.08 * uPulse)
                     * (1.0 - 0.38 * uEnded);

    // Light Mode: white canvas with subtle drifting Gemini Blue & Purple gradients
    vec3 lWhite = vec3(0.992, 0.994, 1.000);
    vec3 lBlue = vec3(0.785, 0.875, 0.998);
    vec3 lPurple = vec3(0.870, 0.815, 0.995);
    vec3 lightBg = mix(lWhite, lBlue, blueMask * blueWeight * 0.66 * reactivity);
    lightBg = mix(lightBg, lPurple, purpleMask * purpleWeight * 0.60 * reactivity);

    // Dark Mode: obsidian black canvas with subtle blue & purple tinges along morphing boundaries
    vec3 dBlack = vec3(0.012, 0.014, 0.022);
    vec3 dBlue = vec3(0.062, 0.158, 0.415);
    vec3 dPurple = vec3(0.155, 0.082, 0.345);
    vec3 darkBg = mix(dBlack, dBlue, blueMask * blueWeight * 0.34 * reactivity);
    darkBg = mix(darkBg, dPurple, purpleMask * purpleWeight * 0.32 * reactivity);

    vec3 bg = mix(lightBg, darkBg, uDark) + dither(gl_FragCoord.xy);
    gl_FragColor = vec4(bg, 1.0);
  }
`;

export const PARTICLE_VERTEX_SHADER = `
  attribute vec3 aDir;
  attribute float aSizeBias;

  uniform vec2 uOrbCenter;
  uniform vec2 uOrbScale;
  uniform float uTime;
  uniform float uEnergy;
  uniform float uRing;
  uniform float uAgent;
  uniform float uListen;
  uniform float uCaller;
  uniform float uProcess;
  uniform float uEnded;
  uniform float uRingBeat;
  uniform float uPulse;
  uniform float uDark;
  uniform vec2 uPointer;
  uniform mat3 uRotMat;
  uniform float uOutPhase;
  uniform float uInPhase;
  uniform float uScanPhase;
  uniform float uDpr;
  uniform float uZMin;
  uniform float uZMax;

  varying float vGlow;
  varying float vGrad;
  varying float vAlpha;
  varying float vOutOfBand;

  vec3 rotY(vec3 p, float a) {
    float c = cos(a), s = sin(a);
    return vec3(p.x * c - p.z * s, p.y, p.x * s + p.z * c);
  }
  vec3 rotX(vec3 p, float a) {
    float c = cos(a), s = sin(a);
    return vec3(p.x, p.y * c - p.z * s, p.y * s + p.z * c);
  }

  void main() {
    vec3 p = normalize(aDir);
    vec3 rotDir = normalize(uRotMat * p);

    // 1. Ring: double-beat pulse across the calm sapphire sphere
    float ringWave = 0.5 + 0.5 * cos(rotDir.y * 2.8 - uTime * 3.5);
    float ringDisp = uRing * uRingBeat * (0.036 + 0.016 * ringWave);
    float ringGlow = uRing * uRingBeat * (0.45 + 0.55 * ringWave);

    // 2. Agent talking: outward rhythmic cobalt-cyan waves expanding smoothly with voice energy
    float outPolar = atan(length(rotDir.xy), rotDir.z);
    float outRipple = 0.5 + 0.5 * sin(outPolar * 3.6 - uOutPhase);
    float outHarmonic = sin(rotDir.x * 2.6 + uOutPhase * 0.65)
                      * cos(rotDir.y * 2.4 - uOutPhase * 0.55) * 0.055 * uEnergy;
    float agentDisp = uAgent * (0.045 + 0.095 * uEnergy + outHarmonic + 0.022 * outRipple * uEnergy);
    float agentGlow = uAgent * pow(outRipple, 1.8) * (0.40 + 0.60 * uEnergy);

    // 2b. Listening: calm, steady, slow breathing sphere at rest
    float listenBreath = 0.016 * sin(uTime * 1.4);
    float listenDisp = uListen * (-0.025 + listenBreath);
    float listenGlow = uListen * 0.06;

    // 3. Caller talking: crisp inward-contracting orchid-violet equatorial equalizer
    float eqWave = 0.5 + 0.5 * cos(rotDir.y * 5.2 + uInPhase * 1.15);
    float inRipple = 0.5 + 0.5 * sin(outPolar * 4.2 + uInPhase);
    float callerDisp = uCaller * (-0.032 * uEnergy + 0.048 * uEnergy * eqWave + 0.022 * inRipple * uEnergy);
    float callerGlow = uCaller * pow(max(inRipple, eqWave * 0.85), 2.0) * (0.38 + 0.62 * uEnergy);

    // 4. Processing: tightened core with sharp high-contrast orbital scan sweep
    vec3 scanAxis = normalize(vec3(sin(uScanPhase * 0.55) * 0.72, cos(uScanPhase * 0.45) * 0.82, 0.42));
    float scanPos = dot(rotDir, scanAxis);
    float scanSweep = sin(uScanPhase * 1.85) * 0.80;
    float scanBand = exp(-pow(scanPos - scanSweep, 2.0) * 28.0);
    float orbitRing = exp(-pow(scanPos, 2.0) * 34.0) * (0.55 + 0.45 * sin(atan(rotDir.y, rotDir.x) * 3.0 + uScanPhase * 3.2));
    float procDisp = uProcess * (-0.11 + 0.048 * scanBand + 0.028 * orbitRing);
    float procGlow = uProcess * clamp(scanBand * 1.35 + orbitRing * 0.9, 0.0, 1.3);

    // 5. Ended: gentle contraction to rest
    float endDisp = uEnded * (-0.08);

    float radius = 1.0 + ringDisp + agentDisp + listenDisp + callerDisp + procDisp + endDisp + 0.032 * uPulse;
    vec3 world = rotDir * radius;

    world = rotY(world, uPointer.x * 0.45);
    world = rotX(world, uPointer.y * 0.34);

    vOutOfBand = (world.z < uZMin || world.z >= uZMax) ? 1.0 : 0.0;
    if (vOutOfBand > 0.5) {
      gl_Position = vec4(2.0, 2.0, 0.0, 1.0);
      gl_PointSize = 0.0;
      return;
    }

    float camDist = 3.2;
    float zCam = camDist - world.z;
    float persp = 2.05 / max(zCam, 0.5);
    vec2 unitNorm = (world.xy * persp) / 0.6745;
    vec2 ndc = uOrbCenter + unitNorm * uOrbScale;
    gl_Position = vec4(ndc, 0.0, 1.0);

    float depth = clamp((world.z + 1.15) / 2.3, 0.0, 1.0);
    vGlow = clamp(ringGlow + agentGlow + callerGlow + procGlow + uPulse * 0.65, 0.0, 1.0);

    // Uniform multi-wave 3D harmonic gradient across the entire sphere
    float gw1 = sin(rotDir.x * 2.2 + rotDir.y * 1.8 + uTime * 0.42);
    float gw2 = cos(rotDir.y * 2.4 - rotDir.z * 2.1 - uTime * 0.34);
    float gw3 = sin(rotDir.z * 1.9 + rotDir.x * 1.6 + uTime * 0.27);
    vGrad = clamp(0.5 + 0.22 * gw1 + 0.16 * gw2 + 0.12 * gw3, 0.0, 1.0);

    float backFade = 0.24 + 0.76 * pow(depth, 1.15);
    float stateVis = (1.0 - 0.58 * uEnded) * (1.0 - 0.24 * uListen) * (0.76 + 0.24 * uEnergy + 0.22 * vGlow);
    vAlpha = backFade * stateVis * mix(0.90, 0.88, uDark);

    float px = (1.15 + 1.25 * depth + 0.72 * vGlow - 0.14 * uListen - 0.25 * uEnded) * (0.82 + 0.36 * aSizeBias) * uDpr;
    gl_PointSize = clamp(px, 1.15, 9.0);
  }
`;

export const PARTICLE_FRAGMENT_SHADER = `
  precision highp float;
  uniform float uRing;
  uniform float uAgent;
  uniform float uListen;
  uniform float uCaller;
  uniform float uProcess;
  uniform float uEnded;
  uniform float uDark;

  varying float vGlow;
  varying float vGrad;
  varying float vAlpha;
  varying float vOutOfBand;

  vec3 evalStop(float t, vec3 c0, vec3 c1, vec3 c2, vec3 c3) {
    float s = clamp(t, 0.0, 1.0) * 3.0;
    if (s < 1.0) return mix(c0, c1, smoothstep(0.0, 1.0, s));
    if (s < 2.0) return mix(c1, c2, smoothstep(0.0, 1.0, s - 1.0));
    return mix(c2, c3, smoothstep(0.0, 1.0, s - 2.0));
  }

  void main() {
    if (vOutOfBand > 0.5) discard;
    vec2 pc = gl_PointCoord - 0.5;
    float r = length(pc);
    if (r > 0.5) discard;

    float disc = smoothstep(0.5, 0.18, r);

    // Light Mode palettes (distinct contrast within Gemini Blue / Indigo / Orchid-Violet)
    vec3 lRi = evalStop(vGrad, vec3(0.22, 0.40, 0.78), vec3(0.30, 0.48, 0.86), vec3(0.42, 0.42, 0.84), vec3(0.48, 0.44, 0.86));
    vec3 lAg = evalStop(vGrad, vec3(0.05, 0.40, 0.92), vec3(0.10, 0.54, 0.98), vec3(0.14, 0.66, 0.98), vec3(0.24, 0.74, 1.00));
    vec3 lLi = evalStop(vGrad, vec3(0.30, 0.38, 0.64), vec3(0.36, 0.44, 0.70), vec3(0.42, 0.44, 0.72), vec3(0.46, 0.46, 0.74));
    vec3 lCa = evalStop(vGrad, vec3(0.48, 0.18, 0.88), vec3(0.62, 0.24, 0.92), vec3(0.76, 0.28, 0.90), vec3(0.84, 0.38, 0.94));
    vec3 lPr = evalStop(vGrad, vec3(0.24, 0.20, 0.72), vec3(0.34, 0.26, 0.84), vec3(0.44, 0.32, 0.92), vec3(0.28, 0.46, 0.94));
    vec3 lEn = vec3(0.42, 0.48, 0.62);

    vec3 lightCol = lRi * uRing + lAg * uAgent + lLi * uListen + lCa * uCaller + lPr * uProcess + lEn * uEnded;
    vec3 lCrest = mix(
      mix(vec3(0.14, 0.68, 1.00), vec3(0.86, 0.36, 0.98), uCaller),
      vec3(0.48, 0.74, 1.00),
      uProcess
    );
    lightCol = mix(lightCol, lCrest, vGlow * 0.58);

    // Dark Mode palettes (distinct Gemini Blue / Slate-Indigo / Orchid-Violet / Bright Indigo Scan)
    vec3 dRi = evalStop(vGrad, vec3(0.30, 0.50, 0.90), vec3(0.38, 0.56, 0.94), vec3(0.48, 0.50, 0.90), vec3(0.56, 0.54, 0.92));
    vec3 dAg = evalStop(vGrad, vec3(0.12, 0.56, 1.00), vec3(0.22, 0.70, 1.00), vec3(0.34, 0.80, 1.00), vec3(0.48, 0.86, 1.00));
    vec3 dLi = evalStop(vGrad, vec3(0.28, 0.36, 0.64), vec3(0.34, 0.42, 0.70), vec3(0.40, 0.44, 0.74), vec3(0.46, 0.48, 0.76));
    vec3 dCa = evalStop(vGrad, vec3(0.58, 0.26, 0.96), vec3(0.72, 0.34, 0.98), vec3(0.84, 0.42, 0.96), vec3(0.92, 0.56, 1.00));
    vec3 dPr = evalStop(vGrad, vec3(0.26, 0.22, 0.76), vec3(0.38, 0.28, 0.88), vec3(0.50, 0.38, 0.96), vec3(0.36, 0.54, 0.98));
    vec3 dEn = vec3(0.46, 0.52, 0.66);

    vec3 darkCol = dRi * uRing + dAg * uAgent + dLi * uListen + dCa * uCaller + dPr * uProcess + dEn * uEnded;
    vec3 dCrest = mix(
      mix(vec3(0.68, 0.92, 1.00), vec3(0.98, 0.76, 1.00), uCaller),
      vec3(0.92, 0.96, 1.00),
      uProcess
    );
    darkCol = mix(darkCol, dCrest, vGlow * 0.72);

    vec3 col = mix(lightCol, darkCol, uDark);
    gl_FragColor = vec4(col, disc * vAlpha);
  }
`;

export function clamp(v: number, lo = 0, hi = 1): number {
  return Math.min(hi, Math.max(lo, v));
}

export function lerp(a: number, b: number, t: number): number {
  return a + (b - a) * t;
}

/** Generate uniformly distributed golden-angle Fibonacci points on the unit sphere. */
export function buildFibonacciSphere(count: number): { dirs: Float32Array; biases: Float32Array } {
  const dirs = new Float32Array(count * 3);
  const biases = new Float32Array(count);
  for (let i = 0; i < count; i++) {
    const y = 1 - (2 * (i + 0.5)) / count;
    const r = Math.sqrt(Math.max(0, 1 - y * y));
    const theta = i * GOLDEN_ANGLE;
    dirs[i * 3] = Math.cos(theta) * r;
    dirs[i * 3 + 1] = y;
    dirs[i * 3 + 2] = Math.sin(theta) * r;
    biases[i] = (i * 0.6180339887) % 1;
  }
  return { dirs, biases };
}

export function randomUnitVec3(): Vec3 {
  const u = Math.random() * 2 - 1;
  const phi = Math.random() * Math.PI * 2;
  const s = Math.sqrt(Math.max(0, 1 - u * u));
  return { x: s * Math.cos(phi), y: u, z: s * Math.sin(phi) };
}

/** Apply an incremental 3D rotation vector `(wx, wy, wz) * dt` and re-orthonormalize. */
export function advanceRotation(m: Mat3, wx: number, wy: number, wz: number, dt: number): Mat3 {
  const ax = wx * dt;
  const ay = wy * dt;
  const az = wz * dt;
  const angle = Math.hypot(ax, ay, az);
  if (angle < 1e-6) return m;
  const ux = ax / angle;
  const uy = ay / angle;
  const uz = az / angle;
  const c = Math.cos(angle);
  const s = Math.sin(angle);
  const t = 1 - c;
  const r: Mat3 = [
    [t * ux * ux + c, t * ux * uy - s * uz, t * ux * uz + s * uy],
    [t * ux * uy + s * uz, t * uy * uy + c, t * uy * uz - s * ux],
    [t * ux * uz - s * uy, t * uy * uz + s * ux, t * uz * uz + c],
  ];
  const out: Mat3 = [
    [0, 0, 0],
    [0, 0, 0],
    [0, 0, 0],
  ];
  for (let row = 0; row < 3; row++) {
    for (let col = 0; col < 3; col++) {
      out[row][col] = r[row][0] * m[0][col] + r[row][1] * m[1][col] + r[row][2] * m[2][col];
    }
  }
  const l0 = Math.hypot(out[0][0], out[1][0], out[2][0]) || 1;
  out[0][0] /= l0;
  out[1][0] /= l0;
  out[2][0] /= l0;
  const d01 = out[0][0] * out[0][1] + out[1][0] * out[1][1] + out[2][0] * out[2][1];
  out[0][1] -= d01 * out[0][0];
  out[1][1] -= d01 * out[1][0];
  out[2][1] -= d01 * out[2][0];
  const l1 = Math.hypot(out[0][1], out[1][1], out[2][1]) || 1;
  out[0][1] /= l1;
  out[1][1] /= l1;
  out[2][1] /= l1;
  out[0][2] = out[1][0] * out[2][1] - out[2][0] * out[1][1];
  out[1][2] = out[2][0] * out[0][1] - out[0][0] * out[2][1];
  out[2][2] = out[0][0] * out[1][1] - out[1][0] * out[0][1];
  return out;
}

export function speechEnvelope(t: number, state: OrbState): number {
  if (state === "ring") return 0.1 + 0.05 * Math.sin(t * 1.5);
  if (state === "listening") return 0.12 + 0.04 * Math.sin(t * 1.4);
  if (state === "processing") return 0.55 + 0.12 * Math.sin(t * 3.4);
  if (state === "ended") return 0.04;
  const phrase = clamp(Math.sin(t * 0.92) + 0.36 * Math.sin(t * 0.41 + 1.8) + 0.36);
  const syllable = 0.5 + 0.5 * Math.sin(t * 8.6 + 1.8 * Math.sin(t * 2.5));
  return 0.18 + 0.82 * phrase * (0.42 + 0.58 * syllable);
}

/** Double-beat ring pulse matching a telephone cadence. */
export function ringDoublePulse(t: number): number {
  const cycle = t % 3.1;
  const p1 = Math.exp(-Math.pow((cycle - 0.25) / 0.14, 2));
  const p2 = Math.exp(-Math.pow((cycle - 0.72) / 0.14, 2));
  return clamp(p1 + p2 * 0.88);
}

export function createShaderProgram(
  gl: WebGLRenderingContext,
  vsSource: string,
  fsSource: string,
): WebGLProgram | null {
  const compile = (type: number, src: string) => {
    const shader = gl.createShader(type);
    if (!shader) return null;
    gl.shaderSource(shader, src);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
      gl.deleteShader(shader);
      return null;
    }
    return shader;
  };
  const vs = compile(gl.VERTEX_SHADER, vsSource);
  const fs = compile(gl.FRAGMENT_SHADER, fsSource);
  if (!vs || !fs) {
    if (vs) gl.deleteShader(vs);
    if (fs) gl.deleteShader(fs);
    return null;
  }
  const prog = gl.createProgram();
  if (!prog) return null;
  gl.attachShader(prog, vs);
  gl.attachShader(prog, fs);
  gl.linkProgram(prog);
  gl.deleteShader(vs);
  gl.deleteShader(fs);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
    gl.deleteProgram(prog);
    return null;
  }
  return prog;
}
