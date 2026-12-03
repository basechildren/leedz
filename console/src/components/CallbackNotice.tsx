import type { Inquiry } from "../types";
import "./AnswerSuggestion.css";

/** The prospect asked to be called: an action for the manager, not a question to answer. */
export function CallbackNotice({ inquiry }: { inquiry: Inquiry }) {
  const asked = inquiry.result?.callback?.asked ?? [];
  if (!asked.length) return null;
  const phone = inquiry.input.phone;
  return (
    <div className="callback-notice" role="note" aria-label="Callback requested">
      <strong>Callback requested: {phone ?? "no number given"}</strong>
      <p className="muted small">
        “{asked[0]}”{phone ? "" : " The reply asked them for the best number to reach them."}
      </p>
    </div>
  );
}
