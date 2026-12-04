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

const ICON_RULES: [RegExp, string][] = [
  [/tours and applying/i, "key"],
  [/price|rent|cost/i, "dollar"],
  [/deposit|guarant|co-?sign/i, "shield"],
  [/fee|receipt|charges?/i, "receipt"],
  [/pay|cashier|money order|check/i, "card"],
  [/screen|verif|credit|background/i, "check"],
  [/utilit|internet|wi-?fi/i, "bolt"],
  [/availab|move[_ -]?in|calendar|date/i, "calendar"],
  [/lease|document|contract|sign/i, "file"],
  [/location|transit|neighbou?r/i, "pin"],
  [/parking|garage|car/i, "car"],
  [/laundry|washer/i, "laundry"],
  [/pet/i, "paw"],
  [/furnish/i, "sofa"],
  [/amenit|feature/i, "sparkle"],
  [/home|unit|room|propert/i, "home"],
  [/photo|image|picture/i, "image"],
  [/occupan|household|tenant|roommate|resident/i, "users"],
  [/shared/i, "door"],
  [/quiet|noise/i, "moon"],
  [/smok|vap/i, "smoke"],
  [/guest|visitor/i, "guest"],
  [/rules?|norms?/i, "list"],
  [/tour|showing|viewing|hours/i, "clock"],
  [/appl|requirement|process/i, "clipboard"],
  [/contact|phone|reach/i, "phone"],
  [/key|access|lock/i, "key"],
  [/saved|answers?|q&a/i, "bookmark"],
  [/other|misc/i, "chat"],
];

export function iconFor(...names: string[]): string {
  for (const name of names) {
    const hit = ICON_RULES.find(([pattern]) => pattern.test(name));
    if (hit) return hit[1];
  }
  return "dots";
}
