import { clockSeconds } from "../format";
import type { Inquiry } from "../types";

export function Timeline({ inquiry }: { inquiry: Inquiry }) {
  const steps: [string, number | null | undefined][] = [
    ["Received", inquiry.created],
    ["Sent to the task queue", inquiry.dispatched],
    ["Picked up by a worker", inquiry.claimed],
    ["Completed", inquiry.completed],
  ];
  return (
    <ol className="timeline">
      {steps.map(([label, at]) => (
        <li key={label} className={at ? "done" : ""}>
          <span className="step-dot" aria-hidden="true" />
          <span>{label}</span>
          <span className="muted tabular">
            {at ? clockSeconds(at) : "—"}
            {at && at !== inquiry.created
              ? ` (+${Math.max(0, Math.round((at - inquiry.created) * 1000))} ms)`
              : ""}
          </span>
        </li>
      ))}
    </ol>
  );
}
