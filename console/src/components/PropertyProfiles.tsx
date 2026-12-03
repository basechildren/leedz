import { useEffect, useState, type FormEvent } from "react";
import { request } from "../api";

type Field = { key: string; label: string; group: string };
type Photo = { caption: string; url: string };
type Question = { question: string; answer: string };
type Profile = {
  revision: number;
  details: Record<string, string>;
  photos: Photo[];
  questions: Question[];
};

export function PropertyProfiles({
  properties,
  property,
  onPropertyChange,
  onBack,
}: {
  properties: Record<string, string>;
  property: string;
  onPropertyChange: (property: string) => void;
  onBack?: () => void;
}) {
  const id = properties[property] ? property : Object.keys(properties)[0];
  return (
    <div className="content">
      <header className="profile-heading">
        <h1>Property profiles</h1>
        {onBack && <button className="button" onClick={onBack}>Back to inquiry</button>}
      </header>
      <label className="profile-property">
        Property
        <select value={id ?? ""} onChange={(event) => onPropertyChange(event.target.value)}>
          {Object.entries(properties).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
        </select>
      </label>
      {id && <ProfileEditor key={id} property={id} />}
    </div>
  );
}

function ProfileEditor({ property }: { property: string }) {
  const path = `/api/properties/${property}/profile`;
  const [fields, setFields] = useState<Field[]>([]);
  const [profile, setProfile] = useState<Profile | null>(null);
  const [saved, setSaved] = useState<Profile | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [loadAttempt, setLoadAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    request<{ fields: Field[]; profile: Profile }>(path, { signal: controller.signal })
      .then((data) => {
        if (controller.signal.aborted) return;
        setFields(data.fields);
        setProfile(data.profile);
        setSaved(data.profile);
      })
      .catch((failure) => {
        if (!controller.signal.aborted) setError(String(failure));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [path, loadAttempt]);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!profile) return;
    setSaving(true);
    setNotice("");
    setError("");
    try {
      const updated = await request<Profile>(path, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(profile),
      });
      setProfile(updated);
      setSaved(updated);
      setNotice("Profile saved. New email replies and phone lookups can use these details.");
    } catch (failure) {
      setError(String(failure));
    } finally {
      setSaving(false);
    }
  }

  if (loading) return <p role="status">Loading profile…</p>;
  if (!profile) {
    return (
      <section className="group">
        <p role="alert">{error}</p>
        <button className="button" onClick={() => {
          setLoading(true);
          setError("");
          setLoadAttempt((attempt) => attempt + 1);
        }}>Retry</button>
      </section>
    );
  }

  function edit(updated: Profile) {
    setProfile(updated);
    setNotice("");
  }

  const dirty = JSON.stringify(profile) !== JSON.stringify(saved);
  return (
    <form className="profile-form" onSubmit={(event) => void save(event)}>
      <p className="muted">
        Saved details may be shared in email and on calls. Leave any unverified field blank.
      </p>
      {Array.from(new Set(fields.map((field) => field.group))).map((group) => (
        <fieldset key={group} disabled={saving}>
          <legend>{group}</legend>
          {group === "Household" && (
            <p className="muted">
              Use household totals and room status. Include only routines residents have agreed
              to share. Keep names, demographics, and contact details private.
            </p>
          )}
          <div className="profile-grid">
            {fields.filter((field) => field.group === group).map((field) => (
              <label key={field.key}>
                {field.label}
                <textarea
                  rows={2}
                  maxLength={1000}
                  value={profile.details[field.key] ?? ""}
                  onChange={(event) => edit({
                    ...profile,
                    details: { ...profile.details, [field.key]: event.target.value },
                  })}
                />
              </label>
            ))}
          </div>
        </fieldset>
      ))}
      <fieldset disabled={saving}>
        <legend>Photos</legend>
        <p className="muted">Add public photo or gallery links that prospects can open.</p>
        {profile.photos.map((photo, index) => (
          <div className="profile-photo" key={index}>
            <label>
              Photo link
              <input
                type="url"
                pattern="https?://.*"
                maxLength={2083}
                required
                value={photo.url}
                onChange={(event) => edit({
                  ...profile,
                  photos: profile.photos.map((current, i) =>
                    i === index ? { ...current, url: event.target.value } : current),
                })}
              />
            </label>
            <label>
              Caption
              <input
                maxLength={120}
                value={photo.caption}
                onChange={(event) => edit({
                  ...profile,
                  photos: profile.photos.map((current, i) =>
                    i === index ? { ...current, caption: event.target.value } : current),
                })}
              />
            </label>
            <button
              type="button"
              className="button"
              aria-label={`Remove photo ${index + 1}`}
              onClick={() => edit({ ...profile, photos: profile.photos.filter((_, i) => i !== index) })}
            >
              Remove
            </button>
          </div>
        ))}
        <button
          type="button"
          className="button"
          disabled={profile.photos.length >= 12}
          onClick={() => edit({ ...profile, photos: [...profile.photos, { url: "", caption: "" }] })}
        >
          Add photo link
        </button>
      </fieldset>
      <fieldset disabled={saving}>
        <legend>Custom questions</legend>
        <p className="muted">Add reusable answers for property details that have no template field.</p>
        {profile.questions.map((entry, index) => (
          <div className="profile-question" key={index}>
            <label>
              Question
              <input
                required
                minLength={2}
                maxLength={240}
                value={entry.question}
                onChange={(event) => edit({
                  ...profile,
                  questions: profile.questions.map((current, i) =>
                    i === index ? { ...current, question: event.target.value } : current),
                })}
              />
            </label>
            <label>
              Answer
              <textarea
                required
                rows={2}
                maxLength={1000}
                value={entry.answer}
                onChange={(event) => edit({
                  ...profile,
                  questions: profile.questions.map((current, i) =>
                    i === index ? { ...current, answer: event.target.value } : current),
                })}
              />
            </label>
            <button
              type="button"
              className="button"
              aria-label={`Remove question ${index + 1}`}
              onClick={() => edit({
                ...profile,
                questions: profile.questions.filter((_, i) => i !== index),
              })}
            >
              Remove
            </button>
          </div>
        ))}
        <button
          type="button"
          className="button"
          disabled={profile.questions.length >= 20}
          onClick={() => edit({
            ...profile,
            questions: [...profile.questions, { question: "", answer: "" }],
          })}
        >
          Add custom question
        </button>
      </fieldset>
      <footer className="profile-actions">
        <button type="submit" className="button primary" disabled={!dirty || saving}>
          {saving ? "Saving…" : "Save profile"}
        </button>
        {notice && <p role="status">{notice}</p>}
        {error && <p role="alert">{error}</p>}
      </footer>
    </form>
  );
}
