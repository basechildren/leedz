import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { request } from "../api";
import type { Input, Sample } from "../types";

export function NewInquiryDialog({
  open,
  properties,
  example,
  voice,
  busy,
  error,
  onClose,
  onSubmit,
}: {
  open: boolean;
  properties: Record<string, string>;
  example: string;
  voice?: string;
  busy: boolean;
  error: string;
  onClose: () => void;
  onSubmit: (input: Input) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [samples, setSamples] = useState<Sample[]>([]);
  const [sample, setSample] = useState("");
  const [property, setProperty] = useState("aspen-court");
  const [reply, setReply] = useState("prospect@example.test");
  const [message, setMessage] = useState("");
  const [phone, setPhone] = useState("");

  useEffect(() => {
    request<Sample[]>("/api/samples")
      .then(setSamples)
      .catch(() => setSamples([]));
  }, []);
  useEffect(() => {
    const el = dialog.current;
    if (!el) return;
    if (open && !el.open) {
      setSample("");
      setMessage("");
      setPhone("");
      el.showModal();
    }
    if (!open && el.open) el.close();
  }, [open]);

  function choose(file: string) {
    setSample(file);
    const picked = samples.find((s) => s.file === file);
    if (file === "example") {
      setMessage(example);
    } else if (picked) {
      setProperty(picked.property);
      setReply(picked.reply_to);
      setMessage(picked.message);
    }
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    const input: Input = { property_id: property, reply_to: reply, message, source_id: crypto.randomUUID() };
    if (phone.trim()) input.phone = phone.trim();
    onSubmit(input);
  }

  return (
    <dialog ref={dialog} onClose={onClose} aria-labelledby="new-title">
      <form onSubmit={submit}>
        <h2 id="new-title">New inquiry</h2>
        <label>
          Start from a sample
          <select value={sample} onChange={(e) => choose(e.target.value)}>
            <option value="">None</option>
            <option value="example">Cat and rent question</option>
            {samples.map((s) => (
              <option key={s.file} value={s.file}>
                {s.persona.split(/[,:(]/)[0].trim()}
              </option>
            ))}
          </select>
        </label>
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
            Reply to
            <input type="email" required value={reply} onChange={(e) => setReply(e.target.value)} />
          </label>
        </div>
        {voice && voice !== "off" && (
          <label>
            Phone (optional)
            <input
              type="tel"
              inputMode="tel"
              autoComplete="off"
              placeholder="+1 303 555 0123"
              maxLength={20}
              value={phone}
              onChange={(e) => setPhone(e.target.value)}
              aria-describedby="phone-hint"
            />
            <span id="phone-hint" className="muted field-hint">
              {voice === "twilio"
                ? "The agent calls this number first, if it is on the allowed list, then emails a recap."
                : "The call rings in the local phone simulator, then a recap is emailed."}
            </span>
          </label>
        )}
        <label>
          Message
          <textarea
            required
            maxLength={6000}
            rows={8}
            value={message}
            onChange={(e) => setMessage(e.target.value)}
          />
        </label>
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        <div className="dialog-actions">
          <button type="button" className="button" onClick={onClose}>
            Cancel
          </button>
          <button className="button primary" disabled={busy || !message.trim()}>
            Submit
          </button>
        </div>
      </form>
    </dialog>
  );
}
