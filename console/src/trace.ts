import type { Inquiry } from "./types";

/** One stage of an inquiry's trip through the system, read from what the inquiry stores. */
export type Stage = {
  label: string;
  at: number | null; // when it happened, if the inquiry stores that
  reached: boolean;
  nodes: string[]; // system map nodes doing the work in this stage
  edges: [string, string][]; // map lines the work moves along
  detail?: string; // shown under the stage in the trace strip
  bad?: boolean;
};

const DELIVERY_LABEL: Record<string, string> = {
  manager: "summary",
  prospect: "reply",
};

/** The stages in the order the worker runs them (workflow.py: claim, analyze, call, email,
 * finish). A stage is reached once the inquiry shows its result, so this follows the real
 * record, not a script. */
export function traceStages(inquiry: Inquiry): Stage[] {
  const call = inquiry.call;
  const sends = Object.entries(inquiry.deliveries ?? {});
  const firstSend = sends.map(([, d]) => d.started ?? Infinity).reduce((a, b) => Math.min(a, b), Infinity);
  const failed = inquiry.state === "FAILED";
  const finished = !!inquiry.completed;
  const intake = inquiry.intake;

  const stages: Stage[] = [];
  if (intake) {
    stages.push({
      label: intake.via === "push" ? "Gmail pushed the email" : "Scheduled poll found the email",
      at: intake.noticed,
      reached: true,
      nodes: intake.via === "push" ? ["inbox", "events"] : ["inbox", "scheduler"],
      edges: intake.via === "push" ? [["inbox", "events"], ["events", "api"]] : [["scheduler", "api"], ["api", "inbox"]],
    });
  }
  stages.push(
    {
      label: "API accepted it",
      at: inquiry.created,
      reached: true,
      nodes: intake ? ["api", "firestore"] : ["clients", "api", "firestore"],
      edges: intake ? [["api", "firestore"]] : [["clients", "api"], ["api", "firestore"]],
    },
    {
      label: "Queued on Pub/Sub",
      at: inquiry.dispatched ?? null,
      reached: !!inquiry.dispatched,
      nodes: ["tasks"],
      edges: [["api", "tasks"]],
    },
    {
      label: "Worker claimed it",
      at: inquiry.claimed ?? null,
      reached: !!inquiry.claimed || failed,
      nodes: ["worker"],
      edges: [["tasks", "worker"]],
    },
  );
  if (failed && !inquiry.result) {
    stages.push({
      label: "Gave up after retries",
      at: inquiry.completed ?? null,
      reached: true,
      nodes: ["dead"],
      edges: [["tasks", "dead"]],
      bad: true,
    });
    return stages;
  }
  stages.push({
    label: "Read the email and found answers",
    at: null,
    reached: !!inquiry.result,
    nodes: ["gemini", "gcs", "redis", "firestore"],
    edges: [["worker", "gemini"], ["worker", "gcs"], ["worker", "redis"], ["worker", "firestore"]],
    detail: inquiry.result ? `${inquiry.result.answers.length} answered, ${inquiry.result.review.length} for you` : undefined,
  });
  if (call && call.status !== "NOT_CALLED") {
    const missed = call.status === "NO-ANSWER" || call.status === "DECLINED";
    // FAILED or UNKNOWN: the call never started (also what the old phone-call setup left).
    const broken =
      !call.answered && !missed && (call.status === "FAILED" || call.status === "UNKNOWN" || finished);
    stages.push({
      label: call.answered
        ? "Talked with the prospect"
        : broken
          ? "Voice call did not start"
          : missed
            ? "Nobody answered"
            : "Waiting to talk",
      at: call.started ?? null,
      reached: true,
      nodes: ["voice"],
      edges: [["worker", "voice"]],
      bad: broken,
      detail: broken
        ? "Emailed instead"
        : call.answered
        ? call.duration
          ? `${call.duration} s`
          : "Live"
        : missed
          ? `${call.status === "DECLINED" ? "Declined" : "No answer"}, emailing instead`
          : "Answer in the console",
    });
  }
  const held = sends.filter(([, d]) => d.status === "REVIEW").length;
  stages.push({
    label: "Emailed",
    at: Number.isFinite(firstSend) ? firstSend : null,
    reached: sends.length > 0,
    nodes: ["gmail"],
    edges: [["worker", "gmail"]],
    detail: sends.length
      ? sends.map(([role, d]) => `${DELIVERY_LABEL[role] ?? role} ${d.status.toLowerCase()}`).join(", ")
      : undefined,
    bad: held > 0,
  });
  stages.push({
    label: failed ? "Failed" : inquiry.state === "ESCALATED" ? "Done, needs you" : "Done",
    at: inquiry.completed ?? null,
    reached: finished,
    nodes: failed ? ["dead"] : ["firestore"],
    edges: failed ? [["tasks", "dead"]] : [["worker", "firestore"]],
    bad: failed,
  });
  return stages;
}

/** How many stages in a row are done: the trace can show up to here. */
export const reachedCount = (stages: Stage[]) => {
  const next = stages.findIndex((s) => !s.reached);
  return next < 0 ? stages.length : next;
};
