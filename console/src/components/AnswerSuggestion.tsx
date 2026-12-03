import { useEffect, useState } from "react";
import { request } from "../api";
import "./AnswerSuggestion.css";

type Suggestion =
  | { target: "field"; field: string; label: string; current: string; value: string; revision: number }
  | { target: "qa"; question: string; value: string; revision: number }
  | { target: "none"; reason: string };

type Profile = {
  revision: number;
  details: Record<string, string>;
  questions: { question: string; answer: string }[];
};

/** Under a typed answer: where it could go in the property details, saved only on Apply. */
export function AnswerSuggestion({
  property,
  question,
  answer,
}: {
  property: string;
  question: string;
  answer: string;
}) {
  const [suggestion, setSuggestion] = useState<Suggestion | null>(null);
  const [asked, setAsked] = useState("");
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState("");
  const [state, setState] = useState<"idle" | "saving" | "saved" | "skipped">("idle");
  const [error, setError] = useState("");
  const typed = answer.trim();

  // Ask once the manager pauses typing; a new answer replaces the old suggestion.
  useEffect(() => {
    if (typed.length < 3 || typed === asked) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      request<Suggestion>(`/api/properties/${property}/suggest`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question, answer: typed }),
        signal: controller.signal,
      })
        .then((s) => {
          setSuggestion(s);
          setAsked(typed);
          setValue(s.target === "none" ? "" : s.value);
          setEditing(false);
          setState("idle");
          setError("");
        })
        .catch((e) => {
          if (!controller.signal.aborted) setError(String(e));
        });
    }, 900);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [typed, asked, property, question]);

  if (!suggestion || !typed || state === "skipped" || suggestion.target === "none") {
    return error ? <p className="muted small">{error}</p> : null;
  }

  async function apply() {
    if (!suggestion || suggestion.target === "none") return;
    setState("saving");
    setError("");
    try {
      const path = `/api/properties/${property}/profile`;
      const { profile } = await request<{ profile: Profile }>(path);
      const text = value.trim();
      const updated =
        suggestion.target === "field"
          ? { ...profile, details: { ...profile.details, [suggestion.field]: text } }
          : { ...profile, questions: [...profile.questions, { question, answer: text }] };
      const response = await fetch(path, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(updated),
      });
      if (response.status === 409) throw new Error("Property details changed meanwhile; Apply again.");
      if (!response.ok) throw new Error(`Saving failed (${response.status}).`);
      setState("saved");
    } catch (e) {
      setState("idle");
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  const where = suggestion.target === "field" ? `Property details → ${suggestion.label}` : "Property details → Q&A";
  if (state === "saved") {
    return (
      <p className="suggestion saved small" role="status">
        Saved to {where}. Later inquiries are answered from it.
      </p>
    );
  }
  return (
    <div className="suggestion small" aria-label="Property details suggestion">
      <p>
        Update <strong>{where}</strong>
        {editing ? ":" : <>: “{value}”?</>}
      </p>
      {editing && (
        <textarea
          rows={2}
          aria-label="Suggested property details text"
          maxLength={2000}
          value={value}
          onChange={(e) => setValue(e.target.value)}
        />
      )}
      <div className="suggestion-actions">
        <button type="button" className="button" disabled={state === "saving" || !value.trim()} onClick={() => void apply()}>
          {state === "saving" ? "Saving…" : "Apply"}
        </button>
        {!editing && (
          <button type="button" className="button" onClick={() => setEditing(true)}>
            Edit
          </button>
        )}
        <button type="button" className="button" onClick={() => setState("skipped")}>
          Skip
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
    </div>
  );
}

/** Tidy an inquiry's stored open questions again (older inquiries split some at line breaks). */
export function RecheckQuestions({
  inquiry,
  onDone,
  onError,
}: {
  inquiry: string;
  onDone: (message: string) => void;
  onError: (message: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  return (
    <button
      type="button"
      className="button"
      disabled={busy}
      title="Merge cut-off questions and tidy their wording. Sends no email."
      onClick={() => {
        setBusy(true);
        request(`/api/inquiries/${inquiry}/recheck-questions`, { method: "POST" })
          .then(() => onDone("Questions re-checked."))
          .catch((e) => onError(String(e)))
          .finally(() => setBusy(false));
      }}
    >
      {busy ? "Re-checking…" : "Re-check questions"}
    </button>
  );
}
