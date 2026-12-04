import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { audioLevels, hangUp, onTalk, ring, startTalk, switchMic, talkSnapshot, toggleMute, type AudioInputDevice } from "../agent";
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
  return talk.id === id
    ? talk
    : {
        ...talk,
        id,
        state: "idle" as const,
        error: "",
        captions: [],
        hearing: false,
        agentSpeaking: false,
        processing: false,
        muted: false,
        devices: [],
        deviceId: "",
      };
}

function MicIcon({ muted }: { muted: boolean }) {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path
        d="M8 1.75a2.25 2.25 0 0 0-2.25 2.25v3.5a2.25 2.25 0 0 0 4.5 0V4A2.25 2.25 0 0 0 8 1.75Z"
        stroke="currentColor"
        strokeWidth="1.4"
      />
      <path
        d="M3.5 7.25a4.5 4.5 0 0 0 9 0M8 11.75v2.5M5.75 14.25h4.5"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
      />
      {muted && (
        <path d="M2.5 2.5 13.5 13.5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
      )}
    </svg>
  );
}

const BAR_WEIGHTS = [0.45, 0.78, 1.0, 0.72, 0.42];

function MicControl({
  muted,
  devices,
  deviceId,
}: {
  muted: boolean;
  devices: AudioInputDevice[];
  deviceId: string;
}) {
  const [menuOpen, setMenuOpen] = useState(false);
  const barsRef = useRef<(HTMLSpanElement | null)[]>([]);
  const wrapRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (muted) {
      barsRef.current.forEach((bar) => {
        if (bar) bar.style.transform = "scaleY(0.22)";
      });
      return;
    }
    let raf = 0;
    const tick = () => {
      const level = audioLevels().mic;
      barsRef.current.forEach((bar, i) => {
        if (!bar) return;
        const scale = 0.22 + 0.78 * Math.min(1, level * (0.65 + BAR_WEIGHTS[i] * 0.75));
        bar.style.transform = `scaleY(${scale.toFixed(3)})`;
      });
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [muted]);

  useEffect(() => {
    if (!menuOpen) return;
    const onPointerDown = (e: PointerEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setMenuOpen(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMenuOpen(false);
    };
    window.addEventListener("pointerdown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [menuOpen]);

  return (
    <div className={muted ? "mic-pill muted" : "mic-pill"} ref={wrapRef}>
      <button
        type="button"
        className="mic-toggle"
        onClick={toggleMute}
        aria-pressed={muted}
        aria-label={muted ? "Unmute microphone" : "Mute microphone"}
        title={muted ? "Unmute microphone" : "Mute microphone"}
      >
        <MicIcon muted={muted} />
        <span className="mic-bars" aria-hidden="true">
          {BAR_WEIGHTS.map((_, i) => (
            <span
              key={i}
              className="mic-bar"
              ref={(el) => {
                barsRef.current[i] = el;
              }}
            />
          ))}
        </span>
      </button>
      {devices.length > 0 && (
        <button
          type="button"
          className="mic-caret"
          aria-haspopup="menu"
          aria-expanded={menuOpen}
          aria-label="Choose microphone"
          title="Choose microphone"
          onClick={() => setMenuOpen((o) => !o)}
        >
          <svg width="12" height="12" viewBox="0 0 12 12" fill="none" aria-hidden="true">
            <path d="M3 4.75 6 7.75l3-3" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </button>
      )}
      {menuOpen && devices.length > 0 && (
        <ul className="mic-menu" role="menu" aria-label="Microphones">
          {devices.map((d) => {
            const active = d.deviceId === deviceId;
            return (
              <li key={d.deviceId} role="none">
                <button
                  type="button"
                  role="menuitemradio"
                  aria-checked={active}
                  className={active ? "mic-option active" : "mic-option"}
                  onClick={() => {
                    setMenuOpen(false);
                    void switchMic(d.deviceId);
                  }}
                >
                  <span className="mic-check" aria-hidden="true">{active ? "✓" : ""}</span>
                  <span className="mic-label">{d.label}</span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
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

  // Live audio playback & smoothed mic VAD drive state immediately; fall back to server activity
  // when viewing a call answered in another tab.
  const orbState: OrbState = ended
    ? "ended"
    : !live
      ? "ring"
      : mine
        ? talk.processing
          ? "processing"
          : talk.agentSpeaking
            ? "agent"
            : !talk.muted && talk.hearing
              ? "caller"
              : "listening"
        : activity === "processing"
          ? "processing"
          : activity === "agent"
            ? "agent"
            : activity === "caller"
              ? "caller"
              : "listening";

  const status = ended
    ? "Conversation ended"
    : talk.state === "connecting"
      ? "Connecting"
      : !live
        ? "Waiting for you to answer"
        : !mine
          ? "Answered in another tab"
          : orbState === "processing"
            ? "Thinking · Checking details"
            : orbState === "agent"
              ? "Agent speaking"
              : orbState === "caller"
                ? "Prospect speaking"
                : talk.muted
                  ? "Listening · Mic muted"
                  : "Listening";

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
      <Orb state={orbState} theme={theme} liveAudio={mine && talk.state === "live"} />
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
        <p className={`call-status state-${orbState}${talk.muted ? " muted" : ""}`} aria-live="polite">
          <span className={live ? `call-dot live state-${orbState}` : "call-dot"} aria-hidden="true" />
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
              <>
                <MicControl muted={talk.muted} devices={talk.devices} deviceId={talk.deviceId} />
                <button type="button" className="call-button hangup" onClick={hangUp}>
                  Hang up
                </button>
              </>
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
