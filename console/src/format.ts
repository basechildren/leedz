import type { OpenQuestion, Result } from "./types";


export const states: Record<string, string> = {
  RECEIVED: "Received",
  PROCESSING: "Processing",
  CALLING: "Calling",
  ANSWERED: "Answered",
  ESCALATED: "Needs manager",
  FAILED: "Failed",
};

const minutes = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
export const clock = (timestamp: number) => minutes.format(timestamp * 1000);

const seconds = new Intl.DateTimeFormat(undefined, {
  hour: "numeric", minute: "2-digit", second: "2-digit",
});
export const clockSeconds = (timestamp: number) => seconds.format(timestamp * 1000);

/** A short display name for an inquiry: the extracted name, else the sender's mailbox. */
export const sender = (name: string | null | undefined, address: string) =>
  name || address.split("@")[0].replace(/[._-]+/g, " ");

const NOTHING_ASKED = "No supported policy question identified.";

/** Open questions still waiting for the manager: escalated and not yet answered in a follow-up.
 * Results stored before reasons existed only have plain `review` strings. */
export function waiting(result: Result | null | undefined): OpenQuestion[] {
  if (!result) return [];
  const open: OpenQuestion[] =
    result.open ??
    result.review
      .filter((q) => q !== NOTHING_ASKED)
      .map((q) => ({ question: q, asked: q, kind: "", reason: "" }));
  const done = new Set((result.resolved ?? []).map((r) => r.question));
  return open.filter((o) => !done.has(o.question));
}
