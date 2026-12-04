import { useEffect, useState, type RefObject } from "react";
import { request } from "../../api";
import { clock } from "../../format";
import type { DocumentInfo } from "../../types";
import {
  PHOTO_TYPES,
  replace,
  type Photo,
  type Profile,
  type Question,
  type Room,
  type TenantNote,
  type Unit,
} from "./types";

export function RoomsAndTenants({
  rooms,
  tenants,
  looksProtected,
  onRoomsChange,
  onTenantsChange,
}: {
  rooms: Room[];
  tenants: TenantNote[];
  looksProtected: (text: string) => boolean;
  onRoomsChange: (rooms: Room[]) => void;
  onTenantsChange: (tenants: TenantNote[]) => void;
}) {
  return (
    <>
      <h3 className="profile-sub">Rooms</h3>
      {rooms.map((room, index) => (
        <div className="profile-row rooms" key={index}>
          <label>
            Room
            <input
              maxLength={60}
              value={room.room}
              onChange={(e) => onRoomsChange(replace(rooms, index, { ...room, room: e.target.value }))}
            />
          </label>
          <label>
            Status
            <select
              value={room.status}
              onChange={(e) =>
                onRoomsChange(replace(rooms, index, { ...room, status: e.target.value as Room["status"] }))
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
              onChange={(e) => onRoomsChange(replace(rooms, index, { ...room, notes: e.target.value }))}
            />
          </label>
          <button
            type="button"
            className="button"
            aria-label={`Remove room ${index + 1}`}
            onClick={() => onRoomsChange(rooms.filter((_, i) => i !== index))}
          >
            Remove
          </button>
        </div>
      ))}
      <button
        type="button"
        className="button"
        disabled={rooms.length >= 20}
        onClick={() => onRoomsChange([...rooms, { room: "", status: "available", notes: "" }])}
      >
        Add room
      </button>

      <h3 className="profile-sub">Tenant lifestyle notes</h3>
      <p className="muted small">Only notes marked "Shared with consent" are ever used in replies.</p>
      {tenants.map((tenant, index) => (
        <div className="profile-row tenants" key={index}>
          <label>
            Label
            <input
              maxLength={60}
              placeholder="Room 2 (never a name)"
              value={tenant.label}
              onChange={(e) => onTenantsChange(replace(tenants, index, { ...tenant, label: e.target.value }))}
            />
          </label>
          <label className={looksProtected(tenant.notes) ? "flagged" : ""}>
            Lifestyle note
            <input
              maxLength={300}
              placeholder="Works nights, quiet during the day"
              value={tenant.notes}
              onChange={(e) => onTenantsChange(replace(tenants, index, { ...tenant, notes: e.target.value }))}
            />
          </label>
          <label className="toggle small">
            <input
              type="checkbox"
              checked={tenant.consent}
              onChange={(e) => onTenantsChange(replace(tenants, index, { ...tenant, consent: e.target.checked }))}
            />
            Shared with consent
          </label>
          <button
            type="button"
            className="button"
            aria-label={`Remove tenant note ${index + 1}`}
            onClick={() => onTenantsChange(tenants.filter((_, i) => i !== index))}
          >
            Remove
          </button>
        </div>
      ))}
      <button
        type="button"
        className="button"
        disabled={tenants.length >= 20}
        onClick={() => onTenantsChange([...tenants, { label: "", notes: "", consent: false }])}
      >
        Add tenant note
      </button>
    </>
  );
}

const UNIT_COLUMNS: [keyof Unit, string][] = [
  ["unit", "Unit or room"],
  ["beds", "Beds"],
  ["baths", "Baths"],
  ["price", "Price"],
  ["available", "Available from"],
];

export function OpenUnitsTable({
  units,
  onChange,
}: {
  units: Unit[];
  onChange: (units: Unit[]) => void;
}) {
  return (
    <>
      <h3 className="profile-sub">Open units</h3>
      {units.length > 0 && (
        <table className="profile-table">
          <thead>
            <tr>
              {UNIT_COLUMNS.map(([, label]) => (
                <th key={label}>{label}</th>
              ))}
              <th />
            </tr>
          </thead>
          <tbody>
            {units.map((row, index) => (
              <tr key={index}>
                {UNIT_COLUMNS.map(([key, label]) => (
                  <td key={key}>
                    <input
                      aria-label={`${label} ${index + 1}`}
                      maxLength={60}
                      value={row[key]}
                      onChange={(e) => onChange(replace(units, index, { ...row, [key]: e.target.value }))}
                    />
                  </td>
                ))}
                <td>
                  <button
                    type="button"
                    className="button"
                    aria-label={`Remove open units row ${index + 1}`}
                    onClick={() => onChange(units.filter((_, i) => i !== index))}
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
        disabled={units.length >= 50}
        onClick={() => onChange([...units, { unit: "", beds: "", baths: "", price: "", available: "" }])}
      >
        Add unit
      </button>
    </>
  );
}

export function PhotoGallery({
  property,
  photos,
  maxPhotos,
  busy,
  uploading,
  fileInput,
  onPhotosChange,
  onUpload,
  onRemove,
}: {
  property: string;
  photos: Photo[];
  maxPhotos: number;
  busy: boolean;
  uploading: boolean;
  fileInput: RefObject<HTMLInputElement | null>;
  onPhotosChange: (photos: Photo[]) => void;
  onUpload: (files: FileList | null) => void;
  onRemove: (photo: Photo) => void;
}) {
  return (
    <>
      <div className="photo-grid">
        {photos.map((photo, index) => (
          <figure key={photo.id} className="photo-card">
            <img src={`/api/properties/${property}/photos/${photo.id}`} alt={photo.caption || photo.name} />
            <figcaption>
              <input
                aria-label={`Caption for ${photo.name || "photo " + (index + 1)}`}
                maxLength={120}
                placeholder="Caption"
                value={photo.caption}
                onChange={(e) => onPhotosChange(replace(photos, index, { ...photo, caption: e.target.value }))}
              />
              <button type="button" className="button" onClick={() => onRemove(photo)}>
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
          disabled={busy || photos.length >= maxPhotos}
          onChange={(e) => onUpload(e.target.files)}
        />
      </label>
    </>
  );
}

export function SavedQuestions({
  questions,
  looksProtected,
  onChange,
}: {
  questions: Profile["questions"];
  looksProtected: (text: string) => boolean;
  onChange: (questions: Question[]) => void;
}) {
  return (
    <>
      {questions.map((entry, index) => (
        <div className="profile-question" key={entry.id ?? `new-${index}`}>
          <label>
            Question
            <input
              required
              minLength={2}
              maxLength={240}
              value={entry.question}
              onChange={(e) => onChange(replace(questions, index, { ...entry, question: e.target.value }))}
            />
          </label>
          <label className={looksProtected(entry.answer) ? "flagged" : ""}>
            Answer
            <textarea
              required
              rows={2}
              maxLength={2000}
              value={entry.answer}
              onChange={(e) => onChange(replace(questions, index, { ...entry, answer: e.target.value }))}
            />
            {entry.at ? <span className="muted small">Saved {clock(entry.at)}</span> : null}
          </label>
          <button
            type="button"
            className="button"
            aria-label={`Delete question ${index + 1}`}
            onClick={() => onChange(questions.filter((_, i) => i !== index))}
          >
            Delete
          </button>
        </div>
      ))}
      <button
        type="button"
        className="button"
        disabled={questions.length >= 200}
        onClick={() => onChange([...questions, { question: "", answer: "" }])}
      >
        Add question
      </button>
    </>
  );
}

export function LeaseDocuments({ property }: { property: string }) {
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
