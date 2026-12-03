import { clockSeconds } from "../format";
import type { Inquiry } from "../types";

export function Timeline({ inquiry }: { inquiry: Inquiry }) {
  const intake = inquiry.intake;
  const steps: [string, number | null | undefined][] = [
    ...(intake
      ? ([
          ["Email arrived in Gmail", intake.received],
          [intake.via === "push" ? "Push notification received" : "Found by the scheduled poll", intake.noticed],
        ] as [string, number | null][])
      : []),
    ["Received", inquiry.created],
    ["Sent to the task queue", inquiry.dispatched],
    ["Picked up by a worker", inquiry.claimed],
    ["Completed", inquiry.completed],
  ];
  const start = intake?.received ?? inquiry.created;
  return (
    <ol className="timeline">
      {steps.map(([label, at]) => (
        <li key={label} className={at ? "done" : ""}>
          <span className="step-dot" aria-hidden="true" />
          <span>{label}</span>
          <span className="muted tabular">
            {at ? clockSeconds(at) : "—"}
            {at && at !== start ? ` (+${Math.max(0, Math.round((at - start) * 1000))} ms)` : ""}
          </span>
        </li>
      ))}
    </ol>
  );
}
