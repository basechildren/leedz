import type { Inquiry, OpenQuestion } from "./types";


export const states: Record<string, string> = {
  RECEIVED: "Received",
  PROCESSING: "Processing",
  CALLING: "Calling",
  ANSWERED: "Answered",
  ESCALATED: "Needs you",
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

const sameKey = (q: string) => q.toLowerCase().replace(/[^\w$]+/g, " ").trim();

/** Questions still waiting for the manager, from the email and the voice conversation, not yet answered
 * in a follow-up (the same list the API accepts answers for). Results stored before reasons
 * existed only have plain `review` strings. */
export function waiting(inquiry: Inquiry): OpenQuestion[] {
  const result = inquiry.result;
  if (!result) return [];
  const open: OpenQuestion[] =
    result.open ??
    result.review
      .filter((q) => q !== NOTHING_ASKED)
      .map((q) => ({ question: q, asked: q, kind: "", reason: "" }));
  const seen = new Set(open.map((o) => sameKey(o.question)));
  for (const turn of inquiry.call?.turns ?? []) {
    for (const q of turn.review) {
      if (seen.has(sameKey(q))) continue;
      seen.add(sameKey(q));
      open.push({ question: q, asked: q, kind: "", reason: "Asked on the call." });
    }
  }
  const done = new Set((result.resolved ?? []).map((r) => r.question));
  return open.filter((o) => !done.has(o.question));
}

const day = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });
/** The time for today's inquiries, the date for older ones. */
export function when(timestamp: number) {
  const date = new Date(timestamp * 1000);
  return date.toDateString() === new Date().toDateString() ? clock(timestamp) : day.format(date);
}
