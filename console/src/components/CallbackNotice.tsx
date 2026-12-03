import { useState } from "react";
import { request } from "../api";
import { clock } from "../format";
import type { Inquiry } from "../types";
import "./AnswerSuggestion.css";

const NAME = "leadpulse.manager-name";

/** The prospect asked to be called: an action for the manager, not a question to answer. */
export function CallbackNotice({
  inquiry,
  onDone,
  onError,
}: {
  inquiry: Inquiry;
  onDone: (message: string) => void;
  onError: (message: string) => void;
}) {
  const [by, setBy] = useState(() => localStorage.getItem(NAME) ?? "");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const callback = inquiry.result?.callback;
  if (!callback?.asked.length) return null;
  const phone = inquiry.input.phone;
  const done = callback.done;

  function mark() {
    setBusy(true);
    localStorage.setItem(NAME, by.trim());
    request(`/api/inquiries/${inquiry.id}/called-back`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ by: by.trim(), note: note.trim() }),
    })
      .then(() => onDone("Marked as called back."))
      .catch((e) => onError(String(e)))
      .finally(() => setBusy(false));
  }

  return (
    <div className="callback-notice" role="note" aria-label="Callback requested">
      <strong>
        {done ? "Called back" : "Callback requested"}: {phone ?? "no number given"}
      </strong>
      {done ? (
        <p className="muted small">
          By {done.by} · {clock(done.at)}
          {done.note ? ` · ${done.note}` : ""}
        </p>
      ) : (
        <>
          <p className="muted small">
            “{callback.asked[0]}”{phone ? "" : " The reply asked them for the best number to reach them."}
          </p>
          <div className="callback-actions">
            <input aria-label="Your name" placeholder="Your name" maxLength={80} value={by} onChange={(e) => setBy(e.target.value)} />
            <input
              aria-label="Callback note"
              placeholder="Note (optional)"
              maxLength={500}
              value={note}
              onChange={(e) => setNote(e.target.value)}
            />
            <button type="button" className="button" disabled={busy} onClick={mark}>
              {busy ? "Saving…" : "Mark as called back"}
            </button>
          </div>
        </>
      )}
    </div>
  );
}
