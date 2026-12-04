import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { request } from "../api";
import type { Input, Sample } from "../types";

export function NewInquiryDialog({
  open,
  properties,
  example,
  voice,
  talkFirst = false,
  busy,
  error,
  onClose,
  onSubmit,
}: {
  open: boolean;
  properties: Record<string, string>;
  example: string;
  voice?: string;
  talkFirst?: boolean; // opened from "Talk to an agent": the box starts ticked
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
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [moveIn, setMoveIn] = useState("");
  const [budget, setBudget] = useState("");
  const [message, setMessage] = useState("");
  const [talk, setTalk] = useState(false);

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
      setName("");
      setPhone("");
      setMoveIn("");
      setBudget("");
      setMessage(talkFirst ? "Hi, I'm interested in this rental and would like to talk it through." : "");
      setTalk(talkFirst);
      el.showModal();
    }
    if (!open && el.open) el.close();
  }, [open, talkFirst]);

  function choose(file: string) {
    setSample(file);
    setName("");
    setPhone("");
    setMoveIn("");
    setBudget("");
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
    if (name.trim()) input.name = name.trim();
    if (phone.trim()) input.phone = phone.trim();
    if (moveIn.trim()) input.move_in = moveIn.trim();
    if (budget.trim()) input.budget = budget.trim();
    if (talk) input.talk = true;
    onSubmit(input);
  }

  return (
    <dialog ref={dialog} onClose={onClose} aria-labelledby="new-title">
      <form onSubmit={submit}>
        <h2 id="new-title">{talk ? "Talk to an agent" : "New inquiry"}</h2>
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
        <div className="form-row">
          <label>
            Your name
            <input
              type="text"
              maxLength={120}
              placeholder="Optional, e.g. Name"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </label>
          <label>
            Phone
            <input
              type="tel"
              maxLength={20}
              placeholder="Optional, US number"
              value={phone}
              onChange={(e) => setPhone(e.target.value)}
            />
          </label>
        </div>
        <details className="caller-extra">
          <summary>More details (move-in date, budget)</summary>
          <div className="form-row">
            <label>
              Move-in target
              <input
                type="text"
                maxLength={60}
                placeholder="Optional, e.g. Feb 1 or ASAP"
                value={moveIn}
                onChange={(e) => setMoveIn(e.target.value)}
              />
            </label>
            <label>
              Monthly budget
              <input
                type="text"
                maxLength={60}
                placeholder="Optional, e.g. $2,200"
                value={budget}
                onChange={(e) => setBudget(e.target.value)}
              />
            </label>
          </div>
        </details>
        {voice === "browser" && (
          <label className="checkbox">
            <input type="checkbox" checked={talk} onChange={(e) => setTalk(e.target.checked)} />
            Talk to an agent first
            <span className="muted field-hint">
              Opens a voice conversation with the agent here, then emails a recap. A phone number in
              the message does the same.
            </span>
          </label>
        )}
        <label>
          Message
          <textarea
            required
            maxLength={6000}
            rows={talkFirst ? 5 : 7}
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
