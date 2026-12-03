import { useEffect, useState } from "react";
import { sender } from "../format";
import type { Inquiry } from "../types";
import { Orb, type Speaker, Waves } from "./Orb";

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
  // The latest transcript line says who spoke last; without one the orb shows both voices.
  const speaker: Speaker = live && last ? (last.who === "caller" ? "caller" : "agent") : null;
  const status = ended
    ? "Call ended"
    : live
      ? speaker === "caller"
        ? "Caller speaking"
        : speaker === "agent"
          ? "Agent speaking"
          : "Live"
      : inquiry.call?.status === "DIALING"
        ? "Ringing"
        : "Placing call";
  return (
    <div className={ended ? "call-stage ended" : "call-stage"} role="dialog" aria-modal="true" aria-label="Phone call">
      <button className="call-minimize" onClick={onMinimize}>
        Minimize
      </button>
      <Waves live={live} />
      <Orb live={live} speaker={speaker} />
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
