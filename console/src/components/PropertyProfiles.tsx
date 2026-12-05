import { useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import { request } from "../api";
import { clock } from "../format";
import { Icon } from "./icons";
import {
  LeaseDocuments,
  OpenUnitsTable,
  PhotoGallery,
  RoomsAndTenants,
  SavedQuestions,
} from "./profile/Sections";
import {
  PHOTO_TYPES,
  iconFor,
  type Field,
  type Photo,
  type Profile,
  type ProfileView,
} from "./profile/types";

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
  const [view, setView] = useState<ProfileView | null>(null);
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

  const protectedPattern = view?.protected_pattern;
  const protectedRegex = useMemo(() => {
    if (!protectedPattern) return null;
    try {
      return new RegExp(protectedPattern, "i");
    } catch {
      return null;
    }
  }, [protectedPattern]);

  const looksProtected = (text: string) => (protectedRegex ? protectedRegex.test(text) : false);

  function accept(data: ProfileView, message = "") {
    setView(data);
    setProfile(data.profile);
    setSaved(data.profile);
    setNotice(message);
    setStale(false);
  }

  useEffect(() => {
    const controller = new AbortController();
    request<ProfileView>(path, { signal: controller.signal })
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

  // Save edits with optimistic concurrency on `revision`; 409 prompts a reload instead of overwriting.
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
          typeof body.detail === "string" ? body.detail : `Save failed (${response.status}).`,
        );
      }
      accept(await response.json(), "Saved. The next inquiry uses these details.");
    } catch (failure) {
      setError(String(failure));
    } finally {
      setSaving(false);
    }
  }

  // Merge server-updated photos and revision without clobbering unsaved form edits.
  function adoptPhotos(fresh: ProfileView) {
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
      let latest: ProfileView | null = null;
      for (const file of Array.from(files)) {
        if (!PHOTO_TYPES.includes(file.type)) throw new Error(`${file.name}: use JPEG, PNG or WebP.`);
        if (file.size > view.limits.photo_bytes) throw new Error(`${file.name} is over 5 MB.`);
        const query = new URLSearchParams({ name: file.name });
        latest = await request<ProfileView>(`/api/properties/${property}/photos?${query}`, {
          method: "POST",
          headers: { "Content-Type": file.type },
          body: file,
        });
      }
      if (latest) {
        adoptPhotos(latest);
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
      const fresh = await request<ProfileView>(`/api/properties/${property}/photos/${photo.id}`, {
        method: "DELETE",
      });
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

  const dirty = JSON.stringify(profile) !== JSON.stringify(saved);
  const groups = Array.from(new Set(view.fields.map((field) => field.group)));
  const busy = saving || uploading;
  const typed = [
    ...view.fields.filter((f) => looksProtected(profile.details[f.key] ?? "")).map((f) => f.label),
    ...profile.rooms.filter((r) => looksProtected(r.notes)).map((r, i) => `Room ${r.room || i + 1}`),
    ...profile.tenants
      .filter((t) => looksProtected(t.notes))
      .map((t, i) => `Tenant note ${t.label || i + 1}`),
    ...profile.questions
      .filter((q) => looksProtected(q.question) || looksProtected(q.answer))
      .map((q) => `Q&A: ${q.question.slice(0, 40)}`),
  ];
  const flagged = Array.from(new Set(dirty ? typed : view.warnings));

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
          onChange={(event) => edit({ ...profile, details: { ...profile.details, [field.key]: event.target.value } })}
        />
      </div>
    );
  };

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
          {group === MOVE_IN && (
            <OpenUnitsTable units={profile.units} onChange={(units) => edit({ ...profile, units })} />
          )}
          {group === HOUSEHOLD && (
            <RoomsAndTenants
              rooms={profile.rooms}
              tenants={profile.tenants}
              looksProtected={looksProtected}
              onRoomsChange={(rooms) => edit({ ...profile, rooms })}
              onTenantsChange={(tenants) => edit({ ...profile, tenants })}
            />
          )}
        </>
      ),
    };
  });

  const at = sections.findIndex((s) => s.title === HOME);
  sections.splice(at < 0 ? sections.length : at + 1, 0, {
    id: "photos",
    title: "Photos",
    icon: "image",
    done: profile.photos.length,
    total: view.limits.photos,
    intro: `When a prospect asks for photos, the first three are attached to the reply. JPEG, PNG or WebP, up to 5 MB each, at most ${view.limits.photos}.`,
    progress: `${profile.photos.length} of ${view.limits.photos}`,
    body: (
      <PhotoGallery
        property={property}
        photos={profile.photos}
        maxPhotos={view.limits.photos}
        busy={busy}
        uploading={uploading}
        fileInput={fileInput}
        onPhotosChange={(photos) => edit({ ...profile, photos })}
        onUpload={(files) => void upload(files)}
        onRemove={(photo) => void removePhoto(photo)}
      />
    ),
  });
  sections.push(
    {
      id: "saved-answers",
      title: "Saved answers",
      icon: "bookmark",
      intro: "Answers you saved from inquiries, and any you add. Each one answers later questions like it.",
      progress: String(profile.questions.length),
      body: (
        <SavedQuestions
          questions={profile.questions}
          looksProtected={looksProtected}
          onChange={(questions) => edit({ ...profile, questions })}
        />
      ),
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
