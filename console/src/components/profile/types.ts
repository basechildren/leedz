export type Field = { key: string; label: string; group: string; hint: string };

export type Unit = {
  unit: string;
  beds: string;
  baths: string;
  price: string;
  available: string;
};

export type Room = { room: string; status: "occupied" | "available"; notes: string };

export type TenantNote = { label: string; notes: string; consent: boolean };

export type Photo = {
  id: string;
  name: string;
  caption: string;
  content_type: string;
  size: number;
};

export type Question = {
  id?: string;
  question: string;
  answer: string;
  at?: number;
  inquiry?: string;
};

export type Profile = {
  revision: number;
  updated: number | null;
  details: Record<string, string>;
  units: Unit[];
  rooms: Room[];
  tenants: TenantNote[];
  photos: Photo[];
  questions: Question[];
};

export type ProfileView = {
  fields: Field[];
  profile: Profile;
  seeded: boolean;
  warnings: string[];
  protected_pattern: string;
  limits: { photos: number; photo_bytes: number };
};

export const PHOTO_TYPES = ["image/jpeg", "image/png", "image/webp"];

export function replace<T>(items: T[], index: number, item: T): T[] {
  return items.map((current, i) => (i === index ? item : current));
}
