import { clockSeconds } from "../format";
import type { Inquiry } from "../types";

const after = (start: number, at?: number | null) =>
  at ? `+${Math.max(0, Math.round((at - start) * 1000))} ms` : "";

/** Workflow pipeline: accepted → published to Pub/Sub → claimed by a worker → completed. */
export function Timeline({ inquiry }: { inquiry: Inquiry }) {
  const steps: [string, number | null | undefined, string][] = [
    ["Received", inquiry.created, "Stored with the outbox entry"],
    ["Dispatched", inquiry.dispatched, "Published to the task queue"],
    ["Claimed", inquiry.claimed, "A worker took it"],
    ["Completed", inquiry.completed, "Answers and emails done"],
  ];
  return (
    <ol className="timeline">
      {steps.map(([label, at, note], i) => (
        <li key={label} className={at ? "done" : ""}>
          <span className="step-dot" aria-hidden="true" />
          <div>
            <strong>{label}</strong>
            <span className="muted">{at ? note : "Waiting"}</span>
          </div>
          <span className="step-time">
            {at ? clockSeconds(at) : ""}
            {i > 0 && at ? <small>{after(inquiry.created, at)}</small> : null}
          </span>
        </li>
      ))}
    </ol>
  );
}
