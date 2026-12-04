import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { request } from "../api";
import { clock } from "../format";
import type { DocumentInfo } from "../types";
import { iconFor } from "./iconFor";
import { Icon } from "./icons";

type Field = { key: string; label: string; group: string; hint: string };
type Unit = {
  unit: string;
  beds: string;
  baths: string;
  price: string;
  available: string;
};
type Room = { room: string; status: "occupied" | "available"; notes: string };
type TenantNote = { label: string; notes: string; consent: boolean };
type Photo = {
  id: string;
  name: string;
  caption: string;
  content_type: string;
  size: number;
};
type Question = {
  id?: string;
  question: string;
  answer: string;
  at?: number;
  inquiry?: string;
};
type Profile = {
  revision: number;
  updated: number | null;
  details: Record<string, string>;
  units: Unit[];
  rooms: Room[];
  tenants: TenantNote[];
  photos: Photo[];
  questions: Question[];
};
type View = {
  fields: Field[];
  profile: Profile;
  seeded: boolean;
  warnings: string[];
  limits: { photos: number; photo_bytes: number };
};

const PHOTO_TYPES = ["image/jpeg", "image/png", "image/webp"];
// Words that suggest a protected characteristic under the Fair Housing Act. The server checks
// the same thing on save; this only shows the warning while typing. "Single-family" is a
// building type, not a trait, as on the server.
const PROTECTED =
  /\b(race|racial|ethnic\w*|asian|hispanic|latin[oax]s?|african|caucasian|arab|nationalit\w*|national origin|immigrants?|citizen\w*|religio\w*|christians?|muslims?|jewish|jews|hindus?|catholics?|buddhists?|atheists?|sikhs?|gay|lesbian|bisexual|transgender|queer|lgbtq?|sexual orientation|gender|male|female|men|women|girls?|guys|boys?|ladies|kids?|child(ren)?|bab(y|ies)|toddlers?|teens?|teenagers?|pregnant|(?<!single[- ])famil(y|ies)|married|disabled|disabilit\w*|handicap\w*|wheelchair|mental(ly)? ill|elderly|seniors?|retirees?)\b|\b(black|white|brown) (people|tenants?|roommates?|residents?|neighbou?rs?|famil(y|ies)|men|women)\b/i;

const looksProtected = (text: string) => PROTECTED.test(text);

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
        <div>
          <h1>Properties</h1>
          <p className="muted">
            Everything a prospect asks before they tour. What you save here answers
            email and calls from the next inquiry on, cited as "Property details".
          </p>
        </div>
        <div className="profile-heading-side">
          <label className="profile-property">
            Property
            <select
              value={id ?? ""}
              onChange={(event) => onPropertyChange(event.target.value)}
            >
              {Object.entries(properties).map(([key, name]) => (
                <option key={key} value={key}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          {onBack && (
            <button className="button" onClick={onBack}>
              Back to inquiry
            </button>
          )}
        </div>
      </header>
      {id && <ProfileEditor key={id} property={id} name={properties[id]} />}
    </div>
  );
}

function ProfileEditor({ property, name }: { property: string; name: string }) {
  const path = `/api/properties/${property}/profile`;
  const [view, setView] = useState<View | null>(null);
  const [profile, setProfile] = useState<Profile | null>(null);
  const [saved, setSaved] = useState<Profile | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [stale, setStale] = useState(false);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const fileInput = useRef<HTMLInputElement>(null);

  function accept(data: View, message = "") {
    setView(data);
    setProfile(data.profile);
    setSaved(data.profile);
    setNotice(message);
    setStale(false);
  }

  useEffect(() => {
    const controller = new AbortController();
    request<View>(path, { signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted) accept(data);
      })
      .catch((failure) => {
        if (!controller.signal.aborted) setError(String(failure));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [path, loadAttempt]);

  function reload() {
    setLoading(true);
    setError("");
    setLoadAttempt((attempt) => attempt + 1);
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!profile) return;
    setSaving(true);
    setNotice("");
    setError("");
    try {
      const response = await fetch(path, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(profile),
      });
      if (response.status === 409) {
        setStale(true);
        return;
      }
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(
          typeof body.detail === "string"
            ? body.detail
            : `Save failed (${response.status}).`,
        );
      }
      accept(
        await response.json(),
        "Saved. The next inquiry uses these details.",
      );
    } catch (failure) {
      setError(String(failure));
    } finally {
      setSaving(false);
    }
  }

  // Photos save on their own. A form with no unsaved edits takes the server's copy; one with
  // edits keeps them and takes only the new photos and revision.
  function adoptPhotos(fresh: View) {
    const unsaved = JSON.stringify(profile) !== JSON.stringify(saved);
    setView(fresh);
    setSaved(fresh.profile);
    setProfile(
      unsaved && profile
        ? {
            ...profile,
            revision: fresh.profile.revision,
            updated: fresh.profile.updated,
            photos: fresh.profile.photos,
          }
        : fresh.profile,
    );
  }

  async function upload(files: FileList | null) {
    if (!files?.length || !view) return;
    setError("");
    setUploading(true);
    try {
      let latest: View | null = null;
      for (const file of Array.from(files)) {
        if (!PHOTO_TYPES.includes(file.type))
          throw new Error(`${file.name}: use JPEG, PNG or WebP.`);
        if (file.size > view.limits.photo_bytes)
          throw new Error(`${file.name} is over 5 MB.`);
        const query = new URLSearchParams({ name: file.name });
        latest = await request<View>(
          `/api/properties/${property}/photos?${query}`,
          {
            method: "POST",
            headers: { "Content-Type": file.type },
            body: file,
          },
        );
      }
      if (latest) {
        const fresh = latest;
        adoptPhotos(fresh);
        setNotice("Photo added.");
      }
    } catch (failure) {
      setError(String(failure));
    } finally {
      setUploading(false);
      if (fileInput.current) fileInput.current.value = "";
    }
  }

  async function removePhoto(photo: Photo) {
    setError("");
    try {
      const fresh = await request<View>(
        `/api/properties/${property}/photos/${photo.id}`,
        {
          method: "DELETE",
        },
      );
      adoptPhotos(fresh);
      setNotice("Photo removed.");
    } catch (failure) {
      setError(String(failure));
    }
  }

  if (loading) return <p role="status">Loading property details…</p>;
  if (!profile || !view) {
    return (
      <section className="group">
        <p role="alert">{error}</p>
        <button className="button" onClick={reload}>
          Retry
        </button>
      </section>
    );
  }

  function edit(updated: Profile) {
    setProfile(updated);
    setNotice("");
  }
  const detail = (key: string, value: string) =>
    edit({ ...profile, details: { ...profile.details, [key]: value } });

  const dirty = JSON.stringify(profile) !== JSON.stringify(saved);
  const groups = Array.from(new Set(view.fields.map((field) => field.group)));
  const busy = saving || uploading;
  const typed = [
    ...view.fields
      .filter((f) => looksProtected(profile.details[f.key] ?? ""))
      .map((f) => f.label),
    ...profile.rooms
      .filter((r) => looksProtected(r.notes))
      .map((r, i) => `Room ${r.room || i + 1}`),
    ...profile.tenants
      .filter((t) => looksProtected(t.notes))
      .map((t, i) => `Tenant note ${t.label || i + 1}`),
    ...profile.questions
      .filter((q) => looksProtected(q.question) || looksProtected(q.answer))
      .map((q) => `Q&A: ${q.question.slice(0, 40)}`),
  ];
  const flagged = Array.from(new Set(dirty ? typed : view.warnings));

  // The label sits beside the textarea (not around it), so the field's name is just its label.
  const textField = (field: Field) => {
    const value = profile.details[field.key] ?? "";
    const id = `detail-${property}-${field.key}`;
    const classes = ["field-tile", value.trim() ? "filled" : "empty", looksProtected(value) ? "flagged" : ""];
    return (
      <div key={field.key} className={classes.filter(Boolean).join(" ")}>
        <label className="field-head" htmlFor={id}>
          <Icon name={iconFor(field.key, field.label, field.group)} className="field-icon" />
          {field.label}
          {!value.trim() && (
            <span className="field-mark" aria-hidden="true">
              Add
            </span>
          )}
        </label>
        <textarea
          id={id}
          rows={1}
          maxLength={2000}
          placeholder={field.hint}
          value={value}
          onChange={(event) => detail(field.key, event.target.value)}
        />
      </div>
    );
  };

  const rooms = (
    <>
      <h3 className="profile-sub">Rooms</h3>
      {profile.rooms.map((room, index) => (
        <div className="profile-row rooms" key={index}>
          <label>
            Room
            <input
              maxLength={60}
              value={room.room}
              onChange={(e) =>
                edit({ ...profile, rooms: replace(profile.rooms, index, { ...room, room: e.target.value }) })
              }
            />
          </label>
          <label>
            Status
            <select
              value={room.status}
              onChange={(e) =>
                edit({
                  ...profile,
                  rooms: replace(profile.rooms, index, { ...room, status: e.target.value as Room["status"] }),
                })
              }
            >
              <option value="available">Available</option>
              <option value="occupied">Occupied</option>
            </select>
          </label>
          <label className={looksProtected(room.notes) ? "flagged" : ""}>
            Notes
            <input
              maxLength={300}
              placeholder="Size, private bath, furnished"
              value={room.notes}
              onChange={(e) =>
                edit({ ...profile, rooms: replace(profile.rooms, index, { ...room, notes: e.target.value }) })
              }
            />
          </label>
          <button
            type="button"
            className="button"
            aria-label={`Remove room ${index + 1}`}
            onClick={() => edit({ ...profile, rooms: profile.rooms.filter((_, i) => i !== index) })}
          >
            Remove
          </button>
        </div>
      ))}
      <button
        type="button"
        className="button"
        disabled={profile.rooms.length >= 20}
        onClick={() =>
          edit({ ...profile, rooms: [...profile.rooms, { room: "", status: "available", notes: "" }] })
        }
      >
        Add room
      </button>

      <h3 className="profile-sub">Tenant lifestyle notes</h3>
      <p className="muted small">Only notes marked "Shared with consent" are ever used in replies.</p>
      {profile.tenants.map((tenant, index) => (
        <div className="profile-row tenants" key={index}>
          <label>
            Label
            <input
              maxLength={60}
              placeholder="Room 2 (never a name)"
              value={tenant.label}
              onChange={(e) =>
                edit({
                  ...profile,
                  tenants: replace(profile.tenants, index, { ...tenant, label: e.target.value }),
                })
              }
            />
          </label>
          <label className={looksProtected(tenant.notes) ? "flagged" : ""}>
            Lifestyle note
            <input
              maxLength={300}
              placeholder="Works nights, quiet during the day"
              value={tenant.notes}
              onChange={(e) =>
                edit({
                  ...profile,
                  tenants: replace(profile.tenants, index, { ...tenant, notes: e.target.value }),
                })
              }
            />
          </label>
          <label className="toggle small">
            <input
              type="checkbox"
              checked={tenant.consent}
              onChange={(e) =>
                edit({
                  ...profile,
                  tenants: replace(profile.tenants, index, { ...tenant, consent: e.target.checked }),
                })
              }
            />
            Shared with consent
          </label>
          <button
            type="button"
            className="button"
            aria-label={`Remove tenant note ${index + 1}`}
            onClick={() => edit({ ...profile, tenants: profile.tenants.filter((_, i) => i !== index) })}
          >
            Remove
          </button>
        </div>
      ))}
      <button
        type="button"
        className="button"
        disabled={profile.tenants.length >= 20}
        onClick={() =>
          edit({ ...profile, tenants: [...profile.tenants, { label: "", notes: "", consent: false }] })
        }
      >
        Add tenant note
      </button>
    </>
  );

  const units = (
    <Table
      title="Open units"
      empty={{ unit: "", beds: "", baths: "", price: "", available: "" }}
      rows={profile.units}
      max={50}
      columns={[
        ["unit", "Unit or room"],
        ["beds", "Beds"],
        ["baths", "Baths"],
        ["price", "Price"],
        ["available", "Available from"],
      ]}
      onChange={(units) => edit({ ...profile, units })}
    />
  );

  const photos = (
    <>
      <div className="photo-grid">
        {profile.photos.map((photo, index) => (
          <figure key={photo.id} className="photo-card">
            <img src={`/api/properties/${property}/photos/${photo.id}`} alt={photo.caption || photo.name} />
            <figcaption>
              <input
                aria-label={`Caption for ${photo.name || "photo " + (index + 1)}`}
                maxLength={120}
                placeholder="Caption"
                value={photo.caption}
                onChange={(e) =>
                  edit({
                    ...profile,
                    photos: replace(profile.photos, index, { ...photo, caption: e.target.value }),
                  })
                }
              />
              <button type="button" className="button" onClick={() => void removePhoto(photo)}>
                Delete
              </button>
            </figcaption>
          </figure>
        ))}
      </div>
      <label className="button upload">
        {uploading ? "Uploading…" : "Upload photos"}
        <input
          ref={fileInput}
          type="file"
          accept={PHOTO_TYPES.join(",")}
          multiple
          hidden
          disabled={busy || profile.photos.length >= view.limits.photos}
          onChange={(e) => void upload(e.target.files)}
        />
      </label>
    </>
  );

  const questions = (
    <>
      {profile.questions.map((entry, index) => (
        <div className="profile-question" key={entry.id ?? `new-${index}`}>
          <label>
            Question
            <input
              required
              minLength={2}
              maxLength={240}
              value={entry.question}
              onChange={(e) =>
                edit({
                  ...profile,
                  questions: replace(profile.questions, index, { ...entry, question: e.target.value }),
                })
              }
            />
          </label>
          <label className={looksProtected(entry.answer) ? "flagged" : ""}>
            Answer
            <textarea
              required
              rows={2}
              maxLength={2000}
              value={entry.answer}
              onChange={(e) =>
                edit({
                  ...profile,
                  questions: replace(profile.questions, index, { ...entry, answer: e.target.value }),
                })
              }
            />
            {entry.at ? <span className="muted small">Saved {clock(entry.at)}</span> : null}
          </label>
          <button
            type="button"
            className="button"
            aria-label={`Delete question ${index + 1}`}
            onClick={() => edit({ ...profile, questions: profile.questions.filter((_, i) => i !== index) })}
          >
            Delete
          </button>
        </div>
      ))}
      <button
        type="button"
        className="button"
        disabled={profile.questions.length >= 200}
        onClick={() => edit({ ...profile, questions: [...profile.questions, { question: "", answer: "" }] })}
      >
        Add question
      </button>
    </>
  );

  // One section per question a prospect asks, in the order they ask it. The server owns the
  // text fields and their groups; the lists (units, rooms, photos) slot in where they belong.
  const filled = (keys: string[]) => keys.filter((k) => profile.details[k]?.trim()).length;
  const sections: Section[] = groups.map((group) => {
    const keys = view.fields.filter((f) => f.group === group).map((f) => f.key);
    const extra = group === MOVE_IN ? [profile.units.length > 0] : group === HOUSEHOLD ? [profile.rooms.length > 0] : [];
    const done = filled(keys) + extra.filter(Boolean).length;
    const total = keys.length + extra.length;
    return {
      id: slug(group),
      title: group,
      icon: iconFor(group),
      intro: INTRO[group] ?? "",
      progress: `${done} of ${total}`,
      done,
      total,
      body: (
        <>
          {group === HOUSEHOLD && <p className="fair-housing">{FAIR_HOUSING}</p>}
          <div className="profile-grid">{view.fields.filter((f) => f.group === group).map(textField)}</div>
          {group === MOVE_IN && units}
          {group === HOUSEHOLD && rooms}
        </>
      ),
    };
  });
  const photoSection: Section = {
    id: "photos",
    title: "Photos",
    icon: "image",
    done: profile.photos.length,
    total: view.limits.photos,
    intro: `When a prospect asks for photos, the first three are attached to the reply. JPEG, PNG or WebP, up to 5 MB each, at most ${view.limits.photos}.`,
    progress: `${profile.photos.length} of ${view.limits.photos}`,
    body: photos,
  };
  const at = sections.findIndex((s) => s.title === HOME);
  sections.splice(at < 0 ? sections.length : at + 1, 0, photoSection);
  sections.push(
    {
      id: "saved-answers",
      title: "Saved answers",
      icon: "bookmark",
      intro: "Answers you saved from inquiries, and any you add. Each one answers later questions like it.",
      progress: String(profile.questions.length),
      body: questions,
    },
    {
      id: "lease-documents",
      title: "Lease documents",
      icon: "file",
      intro: "Replies quote these and link to the cited page.",
      progress: "",
      body: <LeaseDocuments property={property} />,
      readOnly: true,
    },
  );

  return (
    <form className="profile-form" onSubmit={(event) => void save(event)}>
      <div className="profile-layout">
        <nav className="profile-index" aria-label="Sections">
          {sections.map((s) => (
            <a key={s.id} href={`#${s.id}`} className={s.total && s.done === s.total ? "complete" : ""}>
              <Icon name={s.icon} className="index-icon" />
              <span>{s.title}</span>
              <span className="muted tabular">{s.progress}</span>
            </a>
          ))}
        </nav>
        <div className="profile-sections">
          <p className={view.seeded ? "profile-meta draft" : "muted profile-meta"}>
            {view.seeded
              ? "First draft, filled in from the lease documents. Check it, then save."
              : profile.updated
                ? `Last edited ${clock(profile.updated)} · version ${profile.revision}`
                : "Not saved yet."}
          </p>
          {stale && (
            <p role="alert" className="profile-warning">
              Someone else saved {name} since you opened it.{" "}
              <button type="button" className="button text" onClick={reload}>
                Load the latest version
              </button>{" "}
              (your unsaved changes will be lost).
            </p>
          )}
          {flagged.length > 0 && (
            <div role="alert" className="profile-warning">
              <strong>This looks like a protected characteristic:</strong> {flagged.join(", ")}. It is never
              used in replies. Remove it unless it describes the property itself.
            </div>
          )}
          {sections.map((s) => (
            <section key={s.id} id={s.id} className="profile-section" aria-labelledby={`${s.id}-title`}>
              <header className="section-head">
                <span className="section-icon">
                  <Icon name={s.icon} />
                </span>
                <div>
                  <h2 id={`${s.id}-title`}>{s.title}</h2>
                  {s.intro && <p className="muted">{s.intro}</p>}
                </div>
                {s.total ? (
                  <span className="section-progress tabular" title={`${s.done} of ${s.total} filled in`}>
                    <span className="meter" aria-hidden="true">
                      <span style={{ width: `${Math.round(((s.done ?? 0) / s.total) * 100)}%` }} />
                    </span>
                    {s.progress}
                  </span>
                ) : null}
              </header>
              {s.readOnly ? s.body : <fieldset disabled={busy}>{s.body}</fieldset>}
            </section>
          ))}
        </div>
      </div>

      <footer className="profile-actions">
        {dirty ? <span className="muted small">Unsaved changes</span> : <span />}
        {notice && <p role="status">{notice}</p>}
        {error && <p role="alert">{error}</p>}
        <button type="submit" className="button primary" disabled={(!dirty && !view.seeded) || busy}>
          {saving ? "Saving…" : "Save"}
        </button>
      </footer>
    </form>
  );
}

type Section = {
  id: string;
  title: string;
  icon: string;
  intro: string;
  progress: string;
  done?: number;
  total?: number;
  body: ReactNode;
  readOnly?: boolean;
};

// Group names the server sends (profiles.TOPICS); the lists attach to these sections.
const MOVE_IN = "Availability and lease";
const HOME = "The home";
const HOUSEHOLD = "Household and house rules";
const INTRO: Record<string, string> = {
  "Price and fees": "Usually the first question. Give the full monthly cost, not only the base rent.",
  [MOVE_IN]: "When they can move in and for how long. Keep the open units current.",
  [HOME]: "Location, parking, laundry and pets decide most shortlists.",
  "Tours and applying": "How to see the place, and what an application needs.",
  "Contact and other": "How to reach you, and anything else prospects ask about.",
};
const FAIR_HOUSING =
  "Under the US Fair Housing Act, never describe tenants by race, colour, religion, sex, national " +
  "origin, disability or family status (children). Share counts, rooms, shared spaces and house " +
  "norms. Add a tenant's lifestyle note only with their consent, and never a name. Questions " +
  "about residents' characteristics are declined automatically.";

const slug = (text: string) => text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");

function LeaseDocuments({ property }: { property: string }) {
  const [docs, setDocs] = useState<DocumentInfo[] | null>(null);
  useEffect(() => {
    request<DocumentInfo[]>(`/api/documents/${property}`)
      .then(setDocs)
      .catch(() => setDocs([]));
  }, [property]);
  if (!docs) return <p className="muted">Loading…</p>;
  if (!docs.length) return <p className="muted">No documents.</p>;
  return (
    <ul className="plain-list">
      {docs.map((d) => (
        <li key={d.slug}>
          <a href={d.url} target="_blank" rel="noreferrer">
            {d.title}
          </a>
          <span className="muted tabular">
            {d.pages} {d.pages === 1 ? "page" : "pages"}
          </span>
        </li>
      ))}
    </ul>
  );
}

function replace<T>(items: T[], index: number, item: T): T[] {
  return items.map((current, i) => (i === index ? item : current));
}

function Table<T extends Record<string, string>>({
  title,
  rows,
  columns,
  empty,
  max,
  onChange,
}: {
  title: string;
  rows: T[];
  columns: [keyof T & string, string][];
  empty: T;
  max: number;
  onChange: (rows: T[]) => void;
}) {
  return (
    <>
      <h3 className="profile-sub">{title}</h3>
      {rows.length > 0 && (
        <table className="profile-table">
          <thead>
            <tr>
              {columns.map(([, label]) => (
                <th key={label}>{label}</th>
              ))}
              <th />
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr key={index}>
                {columns.map(([key, label]) => (
                  <td key={key}>
                    <input
                      aria-label={`${label} ${index + 1}`}
                      maxLength={60}
                      value={row[key]}
                      onChange={(e) =>
                        onChange(
                          replace(rows, index, {
                            ...row,
                            [key]: e.target.value,
                          }),
                        )
                      }
                    />
                  </td>
                ))}
                <td>
                  <button
                    type="button"
                    className="button"
                    aria-label={`Remove ${title.toLowerCase()} row ${index + 1}`}
                    onClick={() => onChange(rows.filter((_, i) => i !== index))}
                  >
                    Remove
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <button
        type="button"
        className="button"
        disabled={rows.length >= max}
        onClick={() => onChange([...rows, { ...empty }])}
      >
        Add unit
      </button>
    </>
  );
}
