import { useEffect, useRef } from "react";

export type Speaker = "agent" | "caller" | null;
type RGB = readonly [number, number, number];

// Original palette in the blue, violet, teal and rose family. Each blob has a depth: deeper
// blobs move less with the cursor, which is what reads as volume inside the sphere.
const BLOBS: { color: RGB; speed: number; orbit: number; size: number; phase: number; depth: number; voice: Speaker }[] = [
  { color: [66, 133, 244], speed: 0.31, orbit: 0.34, size: 0.62, phase: 0, depth: 0.9, voice: "agent" },
  { color: [155, 114, 203], speed: 0.23, orbit: 0.4, size: 0.55, phase: 2.1, depth: 0.5, voice: "agent" },
  { color: [36, 193, 224], speed: 0.37, orbit: 0.3, size: 0.5, phase: 4.2, depth: 1.2, voice: "caller" },
  { color: [217, 101, 140], speed: 0.19, orbit: 0.38, size: 0.42, phase: 1.3, depth: 0.7, voice: "caller" },
  { color: [120, 170, 255], speed: 0.43, orbit: 0.2, size: 0.3, phase: 3.1, depth: 1.6, voice: null },
];
const PARTICLES = Array.from({ length: 70 }, (_, i) => ({
  angle: (i / 70) * Math.PI * 2 + Math.sin(i * 12.9898) * 3,
  radius: 1.15 + ((i * 37) % 23) / 60,
  tilt: (((i * 53) % 17) / 17 - 0.5) * 1.8,
  speed: 0.15 + ((i * 29) % 11) / 40,
  size: 0.6 + ((i * 17) % 7) / 5,
}));
const BARS = 120;

const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const clamp = (v: number, lo = 0, hi = 1) => Math.min(hi, Math.max(lo, v));

/** How loud the call is right now, 0 to 1. The console receives no audio, so this is a
 * speech-like stand-in: syllables at about 4 per second inside phrases with pauses. While the
 * phone rings it is a slow breath. Time is absolute, so the orb and the waves agree. */
function loudness(t: number, live: boolean) {
  if (!live) return 0.12 + 0.08 * Math.sin(t * 1.6);
  const phrase = clamp(Math.sin(t * 0.9) + 0.35 * Math.sin(t * 0.37 + 2) + 0.3);
  const syllable = 0.5 + 0.5 * Math.sin(t * 11 + 2 * Math.sin(t * 3));
  return 0.18 + 0.82 * phrase * (0.55 + 0.45 * syllable);
}
/** The orb: a sphere of drifting light with orbiting particles and a ring of level bars. It
 * leans toward the cursor, swells with the voice, takes the speaker's colours, and ripples
 * when clicked or while the phone rings. */
export function Orb({ live, speaker, size = 320 }: { live: boolean; speaker: Speaker; size?: number }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const tilt = useRef<HTMLDivElement>(null);
  const props = useRef({ live, speaker });
  const ripples = useRef<{ start: number; strength: number }[]>([]);
  useEffect(() => {
    props.current = { live, speaker };
  }, [live, speaker]);

  useEffect(() => {
    const el = canvas.current;
    const ctx = el?.getContext("2d");
    if (!el || !ctx) return;
    const S = size * 1.9; // room for the particles and bars around the sphere
    const ratio = window.devicePixelRatio || 1;
    el.width = S * ratio;
    el.height = S * ratio;
    ctx.scale(ratio, ratio);
    const c = S / 2;
    const r = size / 2;
    const pointer = { x: 0, y: 0, tx: 0, ty: 0 };
    const weights = new Map<Speaker, number>([
      ["agent", 1],
      ["caller", 1],
      [null, 1],
    ]);
    let level = 0.2;
    let frame = 0;
    let nextRing = 0; // while ringing: two quick ripples, then a pause, like a ring tone
    let second = false;

    const move = (e: PointerEvent) => {
      const box = el.getBoundingClientRect();
      pointer.tx = clamp((e.clientX - (box.left + box.width / 2)) / (window.innerWidth / 2), -1, 1);
      pointer.ty = clamp((e.clientY - (box.top + box.height / 2)) / (window.innerHeight / 2), -1, 1);
    };
    window.addEventListener("pointermove", move);

    const draw = (now: number) => {
      const still = reducedMotion();
      const t = still ? 0 : now / 1000;
      const { live: isLive, speaker: who } = props.current;
      level += (loudness(t, isLive) - level) * 0.12;
      pointer.x += (pointer.tx - pointer.x) * 0.06;
      pointer.y += (pointer.ty - pointer.y) * 0.06;
      for (const key of weights.keys()) {
        const target = !who || key === who || key === null ? 1 : 0.35;
        weights.set(key, weights.get(key)! + (target - weights.get(key)!) * 0.05);
      }
      if (!isLive && !still && now >= nextRing) {
        ripples.current.push({ start: now, strength: 0.7 });
        nextRing = now + (second ? 2600 : 450);
        second = !second;
      }
      if (tilt.current) {
        tilt.current.style.transform = `perspective(900px) rotateX(${(-pointer.y * 10).toFixed(2)}deg) rotateY(${(pointer.x * 10).toFixed(2)}deg)`;
        tilt.current.style.setProperty("--level", level.toFixed(3));
      }

      ctx.clearRect(0, 0, S, S);
      const radius = r * (0.93 + 0.07 * level);

      // Particles on tilted orbits; those behind the sphere first.
      const particles = PARTICLES.map((p) => {
        const a = p.angle + t * p.speed * (0.6 + level);
        const x = Math.cos(a) * r * p.radius;
        const z = Math.sin(a) * r * p.radius;
        const y = z * (p.tilt + pointer.y * 0.4) + x * pointer.x * 0.15;
        return { x: c + x, y: c + y * 0.6, z, size: p.size };
      });
      const dot = (p: (typeof particles)[number]) => {
        const depth = (p.z / (r * 1.6) + 1) / 2; // 0 behind, 1 in front
        ctx.globalAlpha = 0.15 + 0.6 * depth * (0.5 + level);
        ctx.fillStyle = "#cfe0ff";
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.size * (0.6 + depth), 0, Math.PI * 2);
        ctx.fill();
      };
      particles.filter((p) => p.z < 0).forEach(dot);
      ctx.globalAlpha = 1;

      // Level bars around the sphere, coloured by angle.
      if (isLive) {
        ctx.lineCap = "round";
        for (let i = 0; i < BARS; i++) {
          const a = (i / BARS) * Math.PI * 2;
          const n = 0.5 + 0.5 * Math.sin(i * 0.9 + t * 7) * Math.sin(i * 0.23 - t * 3);
          const len = r * 0.2 * level * n;
          if (len < 1) continue;
          const inner = radius + 10;
          ctx.strokeStyle = `hsla(${200 + 130 * (0.5 + 0.5 * Math.sin(a + t * 0.5))}, 85%, 70%, ${0.25 + 0.5 * level})`;
          ctx.lineWidth = 2;
          ctx.beginPath();
          ctx.moveTo(c + Math.cos(a) * inner, c + Math.sin(a) * inner);
          ctx.lineTo(c + Math.cos(a) * (inner + len), c + Math.sin(a) * (inner + len));
          ctx.stroke();
        }
      }

      // The sphere.
      ctx.save();
      ctx.beginPath();
      ctx.arc(c, c, radius, 0, Math.PI * 2);
      ctx.clip();
      const base = ctx.createRadialGradient(c - pointer.x * r * 0.3, c - pointer.y * r * 0.3, 0, c, c, radius);
      base.addColorStop(0, "#1d2448");
      base.addColorStop(1, "#060915");
      ctx.fillStyle = base;
      ctx.fillRect(0, 0, S, S);
      ctx.globalCompositeOperation = "screen";
      for (const b of BLOBS) {
        const a = t * b.speed * (1 + level * 1.5) + b.phase;
        const x = c + Math.cos(a) * r * b.orbit + pointer.x * r * 0.18 * b.depth;
        const y = c + Math.sin(a * 1.3) * r * b.orbit + pointer.y * r * 0.18 * b.depth;
        const size = r * b.size * (0.8 + 0.55 * level);
        const w = weights.get(b.voice)!;
        const g = ctx.createRadialGradient(x, y, 0, x, y, size);
        const [cr, cg, cb] = b.color;
        g.addColorStop(0, `rgba(${cr},${cg},${cb},${0.95 * w})`);
        g.addColorStop(0.5, `rgba(${cr},${cg},${cb},${0.35 * w})`);
        g.addColorStop(1, `rgba(${cr},${cg},${cb},0)`);
        ctx.fillStyle = g;
        ctx.fillRect(0, 0, S, S);
      }
      // Light comes from the cursor's side: a highlight there, a darker rim opposite.
      ctx.globalCompositeOperation = "source-over";
      const hx = c - r * 0.35 + pointer.x * r * 0.35;
      const hy = c - r * 0.45 + pointer.y * r * 0.3;
      const light = ctx.createRadialGradient(hx, hy, 0, hx, hy, r * 0.9);
      light.addColorStop(0, "rgba(255,255,255,0.38)");
      light.addColorStop(1, "rgba(255,255,255,0)");
      ctx.fillStyle = light;
      ctx.fillRect(0, 0, S, S);
      const rim = ctx.createRadialGradient(c - pointer.x * r * 0.2, c - pointer.y * r * 0.2, r * 0.55, c, c, radius);
      rim.addColorStop(0, "rgba(4,6,16,0)");
      rim.addColorStop(1, "rgba(4,6,16,0.78)");
      ctx.fillStyle = rim;
      ctx.fillRect(0, 0, S, S);
      ctx.restore();
      // A thin glassy edge.
      ctx.strokeStyle = `rgba(200,220,255,${0.12 + 0.18 * level})`;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.arc(c, c, radius - 0.5, 0, Math.PI * 2);
      ctx.stroke();

      // Ripples from clicks and rings.
      ripples.current = ripples.current.filter((rp) => now - rp.start < 1600);
      for (const rp of ripples.current) {
        const k = (now - rp.start) / 1600;
        ctx.strokeStyle = `rgba(170,200,255,${(1 - k) * 0.5 * rp.strength})`;
        ctx.lineWidth = 2 * (1 - k) + 0.5;
        ctx.beginPath();
        ctx.arc(c, c, radius + k * r * 0.8, 0, Math.PI * 2);
        ctx.stroke();
      }

      particles.filter((p) => p.z >= 0).forEach(dot);
      ctx.globalAlpha = 1;
      if (!still) frame = requestAnimationFrame(draw);
    };
    frame = requestAnimationFrame(draw);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("pointermove", move);
    };
  }, [size]);

  const S = size * 1.9;
  return (
    <div className="orb" style={{ width: S, height: S }}>
      <div className="orb-tilt" ref={tilt}>
        <div className="orb-halo" style={{ inset: size * 0.3 }} aria-hidden="true" />
        <canvas
          ref={canvas}
          style={{ width: S, height: S }}
          aria-hidden="true"
          onPointerDown={() => ripples.current.push({ start: performance.now(), strength: 1 })}
        />
      </div>
    </div>
  );
}

/** Flowing light along the bottom of the call screen, rising with the voice. */
export function Waves({ live }: { live: boolean }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const liveRef = useRef(live);
  useEffect(() => {
    liveRef.current = live;
  }, [live]);
  useEffect(() => {
    const el = canvas.current;
    const ctx = el?.getContext("2d");
    if (!el || !ctx) return;
    let frame = 0;
    let level = 0.2;
    const colors: RGB[] = [
      [66, 133, 244],
      [155, 114, 203],
      [36, 193, 224],
    ];
    const draw = (now: number) => {
      const still = reducedMotion();
      const t = still ? 0 : now / 1000;
      const w = el.clientWidth;
      const h = el.clientHeight;
      if (el.width !== w) {
        el.width = w;
        el.height = h;
      }
      level += (loudness(t, liveRef.current) - level) * 0.1;
      ctx.clearRect(0, 0, w, h);
      ctx.globalCompositeOperation = "screen";
      colors.forEach(([cr, cg, cb], i) => {
        const amp = h * (0.12 + 0.35 * level) * (1 - i * 0.18);
        const g = ctx.createLinearGradient(0, h - amp * 2.2, 0, h);
        g.addColorStop(0, `rgba(${cr},${cg},${cb},0)`);
        g.addColorStop(1, `rgba(${cr},${cg},${cb},0.55)`);
        ctx.fillStyle = g;
        ctx.beginPath();
        ctx.moveTo(0, h);
        for (let x = 0; x <= w; x += 12) {
          const y =
            h -
            amp *
              (1 +
                0.6 * Math.sin(x / (180 + i * 60) + t * (0.8 + i * 0.3) + i * 2) +
                0.3 * Math.sin(x / 70 - t * 1.7 + i));
          ctx.lineTo(x, y);
        }
        ctx.lineTo(w, h);
        ctx.closePath();
        ctx.fill();
      });
      if (!still) frame = requestAnimationFrame(draw);
    };
    frame = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(frame);
  }, []);
  return <canvas className="call-waves" ref={canvas} aria-hidden="true" />;
}
