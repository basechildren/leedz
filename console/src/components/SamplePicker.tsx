import { useEffect, useState } from "react";
import { request } from "../api";
import type { Inquiry, Sample } from "../types";

/** One button per persona email in SAMPLES_DIR (local stack only). Clicking twice replays it. */
export function SamplePicker({
  onSubmitted,
  onError,
}: {
  onSubmitted: (row: Inquiry, sample: Sample) => void;
  onError: (message: string) => void;
}) {
  const [samples, setSamples] = useState<Sample[]>([]);
  const [busy, setBusy] = useState("");
  useEffect(() => {
    request<Sample[]>("/api/samples")
      .then(setSamples)
      .catch(() => setSamples([]));
  }, []);
  if (!samples.length) return null;
  async function send(sample: Sample) {
    setBusy(sample.file);
    try {
      const row = await request<Inquiry>("/api/samples/" + encodeURIComponent(sample.file), {
        method: "POST",
      });
      onSubmitted(row, sample);
    } catch (e) {
      onError(String(e));
    } finally {
      setBusy("");
    }
  }
  return (
    <div className="samples" aria-label="Persona sample emails">
      <span>Persona emails</span>
      {samples.map((s) => (
        <button
          key={s.file}
          title={s.persona + " · " + s.property}
          disabled={!!busy}
          onClick={() => void send(s)}
        >
          {s.file.replace(/^\d+-/, "").replace(/\.eml$/, "")}
        </button>
      ))}
    </div>
  );
}
