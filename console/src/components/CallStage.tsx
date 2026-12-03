import { useEffect, useState } from "react";
import { sender } from "../format";
import type { Inquiry } from "../types";
import { Orb, type OrbState, type OrbTheme } from "./Orb";

const LIVE = (inquiry: Inquiry) => !!inquiry.call?.answered || inquiry.call?.status === "IN_PROGRESS";
const THEME_KEY = "leadpulse-call-theme";

function readCallTheme(): OrbTheme {
  try {
    return window.localStorage.getItem(THEME_KEY) === "light" ? "light" : "dark";
  } catch {
    return "dark";
  }
}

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
  const [theme, setTheme] = useState<OrbTheme>(readCallTheme);
  const live = LIVE(inquiry) && !ended;
  const elapsed = useElapsed(inquiry.call?.started);
  const activity = inquiry.call?.activity;
  const last = inquiry.call?.transcript?.at(-1);

  // Live activity drives real-time state (speaking, caller listening, or tool lookup);
  // without it, fall back to the latest completed transcript turn.
  const orbState: OrbState = ended
    ? "ended"
    : !live
      ? "ring"
      : activity === "processing"
        ? "processing"
        : activity === "caller" || activity === "agent"
          ? activity
          : last?.who === "caller"
            ? "caller"
            : "agent";

  const status = ended
    ? "Call ended"
    : !live
      ? inquiry.call?.status === "DIALING"
        ? "Ringing"
        : "Placing call"
      : orbState === "processing"
        ? "Checking details"
        : orbState === "caller"
          ? "Caller speaking"
          : last || activity === "agent"
            ? "Agent speaking"
            : "Live";

  const toggleTheme = () => {
    const next: OrbTheme = theme === "dark" ? "light" : "dark";
    setTheme(next);
    try {
      window.localStorage.setItem(THEME_KEY, next);
    } catch {
      // Ignore storage errors in restricted contexts.
    }
  };

  const stageClass = [
    "call-stage",
    theme === "light" ? "light" : "",
    ended ? "ended" : "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <div className={stageClass} role="dialog" aria-modal="true" aria-label="Phone call">
      <Orb state={orbState} theme={theme} />
      <div className="call-actions">
        <button
          type="button"
          className="call-action"
          onClick={toggleTheme}
          aria-label={theme === "dark" ? "Switch call view to light mode" : "Switch call view to dark mode"}
        >
          {theme === "dark" ? "Light mode" : "Dark mode"}
        </button>
        <button type="button" className="call-action" onClick={onMinimize}>
          Minimize
        </button>
      </div>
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
