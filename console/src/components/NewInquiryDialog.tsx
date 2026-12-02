import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { request } from "../api";
import type { Input, Sample } from "../types";

/** Modal form: property, reply address and message, with persona quick-fills. */
export function NewInquiryDialog({
  open,
  properties,
  example,
  busy,
  error,
  onClose,
  onSubmit,
}: {
  open: boolean;
  properties: Record<string, string>;
  example: string;
  busy: boolean;
  error: string;
  onClose: () => void;
  onSubmit: (input: Input) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [samples, setSamples] = useState<Sample[]>([]);
  const [property, setProperty] = useState("aspen-court");
  const [reply, setReply] = useState("prospect@example.test");
  const [message, setMessage] = useState("");

  useEffect(() => {
    request<Sample[]>("/api/samples")
      .then(setSamples)
      .catch(() => setSamples([]));
  }, []);
  useEffect(() => {
    const el = dialog.current;
    if (!el) return;
    if (open && !el.open) {
      setMessage("");
      el.showModal();
    }
    if (!open && el.open) el.close();
  }, [open]);

  function fill(sample: Sample) {
    setProperty(sample.property);
    setReply(sample.reply_to);
    setMessage(sample.message);
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    onSubmit({ property_id: property, reply_to: reply, message, source_id: crypto.randomUUID() });
  }

  return (
    <dialog ref={dialog} onClose={onClose} aria-labelledby="new-title">
      <form onSubmit={submit}>
        <header className="dialog-head">
          <h2 id="new-title">New inquiry</h2>
          <button type="button" className="ghost icon" aria-label="Close" onClick={onClose}>
            ×
          </button>
        </header>
        {!!samples.length && (
          <div className="quickfill">
            <span className="muted">Fill from a persona</span>
            <div className="chips">
              {samples.map((s) => (
                <button type="button" key={s.file} title={s.persona} onClick={() => fill(s)}>
                  {s.file.replace(/^\d+-/, "").replace(/\.eml$/, "").replace(/-/g, " ")}
                </button>
              ))}
            </div>
          </div>
        )}
        <div className="form-row">
          <label>
            Property
            <select value={property} onChange={(e) => setProperty(e.target.value)}>
              {Object.entries(properties).map(([id, name]) => (
                <option key={id} value={id}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          <label>
            Reply address
            <input type="email" required value={reply} onChange={(e) => setReply(e.target.value)} />
          </label>
        </div>
        <label>
          Message
          <textarea
            required
            maxLength={6000}
            rows={8}
            value={message}
            onChange={(e) => setMessage(e.target.value)}
            placeholder="What would you like to know about this property?"
          />
        </label>
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        <footer className="dialog-foot">
          <button type="button" className="ghost" onClick={() => setMessage(example)}>
            Use example
          </button>
          <button className="primary" disabled={busy || !message.trim()}>
            Submit inquiry
          </button>
        </footer>
      </form>
    </dialog>
  );
}
