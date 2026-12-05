import { clockSeconds } from "../format";
import { duration } from "../trace";
import type { Inquiry } from "../types";

type Step = [string, number | null | undefined];

/** Each stored timestamp in order, with the running time since the first one. A Talk to an agent
 * inquiry goes through the queue twice (analysis before the conversation, the emails after it),
 * so the conversation shows as its own steps instead of hiding inside a queue gap. */
export function Timeline({ inquiry }: { inquiry: Inquiry }) {
  const intake = inquiry.intake;
  const call = inquiry.call;
  const steps: Step[] = [
    ...(intake
      ? ([
          ["Email arrived in Gmail", intake.received],
          [intake.via === "push" ? "Push notification received" : "Found by the scheduled poll", intake.noticed],
        ] as Step[])
      : []),
    ["Received", inquiry.created],
    ...(call
      ? ([
          ["Sent to the task queue", call.queued],
          ["Picked up by a worker", call.claimed],
          ["Talk to an agent started ringing", call.started],
          [call.answered ? "Conversation ended" : "Ringing stopped, emailing instead", call.ended],
          ["Sent to the task queue again for the emails", inquiry.dispatched],
          ["Picked up by a worker", inquiry.claimed],
        ] as Step[])
      : ([
          ["Sent to the task queue", inquiry.dispatched],
          ["Picked up by a worker", inquiry.claimed],
        ] as Step[])),
    ["Completed", inquiry.completed],
  ];
  const start = intake?.received ?? inquiry.created;
  return (
    <ol className="timeline">
      {steps.map(([label, at], i) => (
        <li key={`${i}-${label}`} className={at ? "done" : ""}>
          <span className="step-dot" aria-hidden="true" />
          <span>{label}</span>
          <span className="muted tabular">
            {at ? clockSeconds(at) : "—"}
            {at && at !== start ? ` (+${duration(Math.max(0, at - start))})` : ""}
          </span>
        </li>
      ))}
    </ol>
  );
}
