import { useEffect, useRef, useState } from "react";
import { sender } from "../format";
import type { Inquiry } from "../types";

// Light blobs drifting inside a sphere: blue, violet, teal and rose.
const BLOBS = [
  { color: [66, 133, 244], speed: 0.31, orbit: 0.34, size: 0.62, phase: 0 },
  { color: [155, 114, 203], speed: 0.23, orbit: 0.4, size: 0.55, phase: 2.1 },
  { color: [36, 193, 224], speed: 0.37, orbit: 0.3, size: 0.5, phase: 4.2 },
  { color: [217, 101, 140], speed: 0.19, orbit: 0.38, size: 0.42, phase: 1.3 },
] as const;

const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** How lively the orb is: a slow breath while ringing, a speech-like swell once answered. The
 * console has no audio, so the swell is a smooth stand-in built from a few sines. */
function energy(t: number, live: boolean) {
  if (!live) return 0.15 + 0.1 * Math.sin(t * 1.6);
  const speech = Math.sin(t * 2.3) * Math.sin(t * 0.7 + 1) + 0.5 * Math.sin(t * 5.1 + Math.sin(t));
  return Math.min(1, Math.max(0.2, 0.55 + 0.35 * speech));
}

/** The orb: a canvas sphere whose colours swirl and swell with the call. */
export function Orb({ live, size = 300 }: { live: boolean; size?: number }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const halo = useRef<HTMLDivElement>(null);
  const liveRef = useRef(live);
  useEffect(() => {
    liveRef.current = live;
  }, [live]);

  useEffect(() => {
    const el = canvas.current;
    const ctx = el?.getContext("2d");
    if (!el || !ctx) return;
    const ratio = window.devicePixelRatio || 1;
    el.width = size * ratio;
    el.height = size * ratio;
    ctx.scale(ratio, ratio);
    const r = size / 2;
    let level = 0.2;
    let frame = 0;
    const start = performance.now();

    const draw = (now: number) => {
      const t = reducedMotion() ? 0 : (now - start) / 1000;
      level += (energy(t, liveRef.current) - level) * 0.08; // ease toward the target
      ctx.clearRect(0, 0, size, size);
      ctx.save();
      ctx.beginPath();
      ctx.arc(r, r, r * (0.92 + 0.06 * level), 0, Math.PI * 2);
      ctx.clip();

      const base = ctx.createRadialGradient(r, r, 0, r, r, r);
      base.addColorStop(0, "#1b2140");
      base.addColorStop(1, "#070a17");
      ctx.fillStyle = base;
      ctx.fillRect(0, 0, size, size);

      ctx.globalCompositeOperation = "screen";
      for (const b of BLOBS) {
        const a = t * b.speed * (1 + level) + b.phase;
        const x = r + Math.cos(a) * r * b.orbit;
        const y = r + Math.sin(a * 1.3) * r * b.orbit;
        const radius = r * b.size * (0.85 + 0.45 * level);
        const g = ctx.createRadialGradient(x, y, 0, x, y, radius);
        const [cr, cg, cb] = b.color;
        g.addColorStop(0, `rgba(${cr},${cg},${cb},0.95)`);
        g.addColorStop(0.5, `rgba(${cr},${cg},${cb},0.35)`);
        g.addColorStop(1, `rgba(${cr},${cg},${cb},0)`);
        ctx.fillStyle = g;
        ctx.fillRect(0, 0, size, size);
      }

      // Shading that makes it read as a sphere: a soft highlight above, a darker rim below.
      ctx.globalCompositeOperation = "source-over";
      const light = ctx.createRadialGradient(r * 0.7, r * 0.55, 0, r * 0.7, r * 0.55, r * 0.9);
      light.addColorStop(0, "rgba(255,255,255,0.35)");
      light.addColorStop(1, "rgba(255,255,255,0)");
      ctx.fillStyle = light;
      ctx.fillRect(0, 0, size, size);
      const rim = ctx.createRadialGradient(r, r * 0.85, r * 0.55, r, r, r);
      rim.addColorStop(0, "rgba(4,6,16,0)");
      rim.addColorStop(1, "rgba(4,6,16,0.75)");
      ctx.fillStyle = rim;
      ctx.fillRect(0, 0, size, size);
      ctx.restore();

      halo.current?.style.setProperty("--level", level.toFixed(3));
      if (!reducedMotion()) frame = requestAnimationFrame(draw);
    };
    frame = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(frame);
  }, [size]);

  return (
    <div className="orb" style={{ width: size, height: size }}>
      <div className="orb-halo" ref={halo} aria-hidden="true" />
      <canvas ref={canvas} style={{ width: size, height: size }} aria-hidden="true" />
    </div>
  );
}

const LIVE = (inquiry: Inquiry) => !!inquiry.call?.answered || inquiry.call?.status === "IN_PROGRESS";

function useElapsed(started: number | undefined) {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(timer);
  }, []);
  if (!started) return "";
  const s = Math.max(0, Math.floor(now - started));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

/** Full-screen view of a phone call in progress. It opens by itself when a call starts. */
export function CallStage({
  inquiry,
  ended,
  properties,
  onMinimize,
}: {
  inquiry: Inquiry;
  ended: boolean;
  properties: Record<string, string>;
  onMinimize: () => void;
}) {
  const live = LIVE(inquiry) && !ended;
  const elapsed = useElapsed(inquiry.call?.started);
  const last = inquiry.call?.transcript?.at(-1);
  const status = ended ? "Call ended" : live ? "Live" : inquiry.call?.status === "DIALING" ? "Ringing" : "Placing call";
  return (
    <div className={ended ? "call-stage ended" : "call-stage"} role="dialog" aria-modal="true" aria-label="Phone call">
      <button className="call-minimize" onClick={onMinimize}>
        Minimize
      </button>
      <Orb live={live} />
      <div className="call-text">
        <p className="call-status" aria-live="polite">
          <span className={live ? "call-dot live" : "call-dot"} aria-hidden="true" />
          {status}
          {elapsed && !ended ? ` · ${elapsed}` : ""}
        </p>
        <h2>{sender(inquiry.result?.fields.name, inquiry.input.reply_to)}</h2>
        <p className="call-sub">
          {inquiry.call?.phone} · {properties[inquiry.input.property_id]}
        </p>
        {last && (
          <p className="call-line">
            <span>{last.who === "caller" ? "Caller" : "Agent"}</span> {last.text}
          </p>
        )}
      </div>
    </div>
  );
}

/** The call, minimized: a small pill in the corner that reopens the full view. */
export function CallPill({ inquiry, onOpen }: { inquiry: Inquiry; onOpen: () => void }) {
  const elapsed = useElapsed(inquiry.call?.started);
  return (
    <button className="call-pill" onClick={onOpen}>
      <span className="call-pill-orb" aria-hidden="true" />
      On a call with{" "}
      <span className="call-pill-name">{sender(inquiry.result?.fields.name, inquiry.input.reply_to)}</span>
      {elapsed ? ` · ${elapsed}` : ""}
    </button>
  );
}
