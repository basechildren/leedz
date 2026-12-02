// Display helpers shared by the console components.

import type { StatusReport } from "./types";

export const OVERALL_LABEL: Record<StatusReport["overall"], string> = {
  operational: "All systems operational",
  degraded: "Degraded performance",
  partial_outage: "Partial outage",
  major_outage: "Major outage",
};

export const states: Record<string, string> = {
  RECEIVED: "Received",
  PROCESSING: "Processing",
  CALLING: "Calling",
  ANSWERED: "Answered",
  ESCALATED: "Needs manager",
  FAILED: "Failed",
};

export const clock = (n: number) =>
  new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" }).format(n * 1000);

export const clockSeconds = (n: number) =>
  new Intl.DateTimeFormat(undefined, {
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
  }).format(n * 1000);

/** A short display name for an inquiry: the extracted name, else the sender's mailbox. */
export const sender = (name: string | null | undefined, address: string) =>
  name || address.split("@")[0].replace(/[._-]+/g, " ");
