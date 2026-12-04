import { useEffect, useState, useSyncExternalStore } from "react";
import { hangUp, onTalk, ring, startTalk, talkSnapshot } from "../agent";
import { request } from "../api";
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

function useTalk(id: string) {
  const talk = useSyncExternalStore(onTalk, talkSnapshot);
  return talk.id === id ? talk : { ...talk, id, state: "idle" as const, error: "", captions: [], hearing: false };
}

/** Full-screen view of Talk to an agent. It opens by itself when an inquiry waits for a session. */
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
  const [declining, setDeclining] = useState(false);
  const talk = useTalk(inquiry.id);
  const live = LIVE(inquiry) && !ended;
  const mine = talk.state === "connecting" || talk.state === "live";
  const elapsed = useElapsed(inquiry.call?.started);
  const activity = inquiry.call?.activity;
  const last = inquiry.call?.transcript?.at(-1);
  // Captions stream over the session's socket as each side speaks; the saved transcript (one
  // line per finished turn) is the fallback, e.g. in another tab.
  const captions = mine && talk.captions.length ? talk.captions.slice(-2) : last ? [last] : [];
  const speaking = mine ? talk.captions.at(-1)?.who : undefined;

  // Live activity drives real-time state (speaking, caller listening, or tool lookup);
  // without it, fall back to the latest completed transcript turn.
  const orbState: OrbState = ended
    ? "ended"
    : !live
      ? "ring"
      : activity === "processing"
        ? "processing"
        : talk.hearing
          ? "caller"
          : speaking
            ? speaking
            : activity === "caller" || activity === "agent"
              ? activity
              : last?.who === "caller"
                ? "caller"
                : "agent";

  const status = ended
    ? "Conversation ended"
    : talk.state === "connecting"
      ? "Connecting"
      : !live
        ? "Waiting for you to answer"
        : !mine
          ? "Answered in another tab"
          : orbState === "processing"
            ? "Checking details"
            : orbState === "caller"
              ? "Prospect speaking"
              : last || activity === "agent"
                ? "Agent speaking"
                : "Live";

  // Ring while the conversation waits for someone to answer; stop on Answer, Decline or close.
  const waiting = !ended && !live && talk.state === "idle" && !declining;
  useEffect(() => {
    ring(waiting);
    return () => ring(false);
  }, [waiting]);

  const answer = () => {
    ring(false);
    void startTalk(inquiry.id);
  };
  const decline = () => {
    setDeclining(true);
    request(`/api/inquiries/${encodeURIComponent(inquiry.id)}/decline`, { method: "POST" })
      .catch(() => undefined)
      .finally(() => setDeclining(false));
  };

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
    <div className={stageClass} role="dialog" aria-modal="true" aria-label="Talk to an agent">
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
        <p className="call-sub">{properties[inquiry.input.property_id]}</p>
        <div className="call-captions" aria-live="polite">
          {captions.map((line, i) => (
            // The newest line is what is being said now: bold and bright. Earlier ones fade.
            <p
              key={`${captions.length}-${i}`}
              className={`call-line ${line.who}${i === captions.length - 1 ? " current" : " earlier"}`}
            >
              <span>{line.who === "caller" ? "You" : "Agent"}</span> {line.text}
            </p>
          ))}
        </div>
        {mine && talk.state === "live" && (
          <p className={talk.hearing ? "call-mic on" : "call-mic"}>
            {talk.hearing ? "Hearing you" : "Microphone on, listening"}
          </p>
        )}
        {talk.error && (
          <p role="alert" className="call-error">
            {talk.error}
          </p>
        )}
        {!ended && (
          <div className="call-controls">
            {!live && talk.state !== "connecting" ? (
              <>
                <button type="button" className="call-button answer" onClick={answer}>
                  Answer
                </button>
                <button type="button" className="call-button" onClick={decline} disabled={declining}>
                  Decline
                </button>
              </>
            ) : mine ? (
              <button type="button" className="call-button hangup" onClick={hangUp}>
                Hang up
              </button>
            ) : null}
          </div>
        )}
      </div>
    </div>
  );
}

/** The conversation, minimized: a small pill in the corner that reopens the full view. */
export function CallPill({ inquiry, onOpen }: { inquiry: Inquiry; onOpen: () => void }) {
  const elapsed = useElapsed(inquiry.call?.started);
  return (
    <button className="call-pill" onClick={onOpen}>
      <span className="call-pill-orb" aria-hidden="true" />
      {LIVE(inquiry) ? "Talking with" : "Waiting to talk with"}{" "}
      <span className="call-pill-name">{sender(inquiry.result?.fields.name, inquiry.input.reply_to)}</span>
      {elapsed ? ` · ${elapsed}` : ""}
    </button>
  );
}
