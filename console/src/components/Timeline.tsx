import type { Inquiry } from "../types";

const time = (t?: number | null) =>
  t ? new Date(t * 1000).toLocaleTimeString(undefined, { hour12: false }) : "";
const gap = (a?: number | null, b?: number | null) =>
  a && b ? `+${((b - a) * 1000).toFixed(0)} ms` : "";

/** Workflow timeline: accepted → outbox dispatched → claimed by a worker → completed. */
export function Timeline({ inquiry }: { inquiry: Inquiry }) {
  const steps: [string, number | null | undefined, string][] = [
    ["Received", inquiry.created, "stored with outbox pending"],
    ["Dispatched", inquiry.dispatched, "published to Pub/Sub"],
    ["Claimed", inquiry.claimed, `attempt ${inquiry.generation}`],
    ["Completed", inquiry.completed, inquiry.state.toLowerCase()],
  ];
  return (
    <div className="timeline" aria-label="Workflow timeline">
      <ol>
        {steps.map(([label, at, note], i) => (
          <li key={label} className={at ? "done" : ""}>
            <strong>{label}</strong>
            <span>{at ? time(at) : "—"}</span>
            <small>
              {at ? note : ""} {i > 0 ? gap(inquiry.created, at) : ""}
            </small>
          </li>
        ))}
      </ol>
      <p className="timeline-meta">
        Outbox <b>{inquiry.outbox}</b> · attempts <b>{inquiry.generation}</b>
        {inquiry.last_error ? (
          <>
            {" "}
            · last error <b>{inquiry.last_error}</b>
          </>
        ) : null}
      </p>
    </div>
  );
}
