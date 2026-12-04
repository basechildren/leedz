import { useState } from "react";
import { request } from "../api";
import { clock, waiting } from "../format";
import type { Inquiry } from "../types";
import { AnswerSuggestion } from "./AnswerSuggestion";
import { CallbackNotice } from "./CallbackNotice";

// randomUUID needs a secure context (https or localhost); a LAN address over http falls back.
const newId = () =>
  typeof crypto.randomUUID === "function"
    ? crypto.randomUUID().replace(/-/g, "")
    : Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");

/** The manager answers the questions the documents could not, and the prospect gets them in
 * one follow-up email. The id is kept until the send succeeds, so a retry (a double click, a
 * dropped response) returns the first result instead of emailing twice. */
/** Why a question was held back, as a short tag a viewer can read at a glance. */
const KIND: Record<string, string> = {
  negotiation: "Negotiation",
  lease_change: "Lease change",
  instruction: "Instruction",
  not_in_documents: "Not in documents",
  partial: "Partly answered",
  tenant_privacy: "Tenant privacy",
  profile_needed: "Missing property detail",
  tour_request: "Tour request",
  conflict: "Documents disagree",
};

export function FollowUpForm({
  inquiry,
  onSent,
  onError,
  onEditProfile,
}: {
  inquiry: Inquiry;
  onSent: (message: string) => void;
  onError: (message: string) => void;
  onEditProfile: () => void;
}) {
  const open = waiting(inquiry);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [keep, setKeep] = useState<Record<string, boolean>>({});
  const [followUpId, setFollowUpId] = useState(newId);
  const [sending, setSending] = useState(false);
  const sent = Object.values(inquiry.followups ?? {}).sort((a, b) => a.started - b.started);
  const ready = open.some((o) => drafts[o.question]?.trim());
  const terminal = ["ANSWERED", "ESCALATED", "FAILED"].includes(inquiry.state);

  async function send() {
    setSending(true);
    try {
      const row = await request<Inquiry>(`/api/inquiries/${inquiry.id}/follow-up`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          follow_up_id: followUpId,
          answers: open
            .filter((o) => drafts[o.question]?.trim())
            .map((o) => ({
              question: o.question,
              answer: drafts[o.question],
              save_to_notes: !!keep[o.question],
            })),
        }),
      });
      const status = row.followups?.[followUpId]?.status ?? "";
      if (status === "REVIEW") {
        onError("The follow-up could not be sent. It was not retried; check the delivery settings.");
      } else {
        onSent(status === "CAPTURED" ? "Follow-up captured (capture mode)." : "Follow-up sent.");
      }
      setDrafts({});
      setKeep({});
      setFollowUpId(newId());
    } catch (e) {
      onError(String(e));
    } finally {
      setSending(false);
    }
  }

  if (!open.length && !sent.length) return <CallbackNotice inquiry={inquiry} onDone={onSent} onError={onError} />;
  return (
    <section className={open.length ? "block needs" : "block"}>
      <h3>{open.length ? `Needs your answer (${open.length})` : "Your follow-up"}</h3>
      {!!open.length && (
        <>
          <ol className="open-questions">
            {open.map((o) => (
              <li key={o.question}>
                <p className="question">
                  {o.question}
                  {KIND[o.kind] && <span className={`chip kind ${o.kind}`}>{KIND[o.kind]}</span>}
                </p>
                {o.reason && <p className="muted small">{o.reason}</p>}
                {o.kind !== "instruction" && o.kind !== "tenant_privacy" && terminal && (
                  <>
                    <textarea
                      rows={2}
                      aria-label={`Answer: ${o.question}`}
                      placeholder="Type your answer for the prospect"
                      value={drafts[o.question] ?? ""}
                      onChange={(e) => setDrafts({ ...drafts, [o.question]: e.target.value })}
                    />
                    <label className="toggle small">
                      <input
                        type="checkbox"
                        checked={!!keep[o.question]}
                        onChange={(e) => setKeep({ ...keep, [o.question]: e.target.checked })}
                      />
                      Save to property details
                    </label>
                    <AnswerSuggestion
                      property={inquiry.input.property_id}
                      question={o.question}
                      answer={drafts[o.question] ?? ""}
                    />
                  </>
                )}
              </li>
            ))}
          </ol>
          {terminal && (
            <div className="actions">
              <button className="button" type="button" onClick={onEditProfile}>
                Edit property details
              </button>
              <button className="button primary" disabled={!ready || sending} onClick={() => void send()}>
                {sending ? "Sending…" : "Send follow-up"}
              </button>
            </div>
          )}
        </>
      )}
      <CallbackNotice inquiry={inquiry} onDone={onSent} onError={onError} />
      {!!sent.length && (
        <ul className="followups">
          {sent.map((f) => (
            <li key={f.id}>
              <p className="muted small">
                Follow-up to {f.recipient} · {f.status.toLowerCase()} · {clock(f.started)}
                {f.reason ? ` (${f.reason})` : ""}
              </p>
              {f.answers.map((a) => (
                <div key={a.question}>
                  <p className="question">{a.question}</p>
                  <p>{a.answer}</p>
                </div>
              ))}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
