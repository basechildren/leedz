// Which icon (see icons.tsx) fits a property field key or section name.

// Field keys and group names (from profiles.TOPICS) matched by the first rule that fits.
const RULES: [RegExp, string][] = [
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
    const hit = RULES.find(([pattern]) => pattern.test(name));
    if (hit) return hit[1];
  }
  return "dots";
}
