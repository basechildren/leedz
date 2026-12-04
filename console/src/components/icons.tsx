// Small line icons (24 x 24, 1.75 stroke) for the Properties page. Drawn here so the page needs
// no icon library. iconFor.ts picks one for a field or section; anything unknown gets three dots.

const PATHS: Record<string, string> = {
  dollar: "M12 3v18M16.5 7.5c0-1.7-2-3-4.5-3s-4.5 1.3-4.5 3 2 2.6 4.5 3 4.5 1.3 4.5 3-2 3-4.5 3-4.5-1.3-4.5-3",
  calendar: "M4 6h16v14H4zM4 10h16M8 3v4M16 3v4",
  home: "M3 11 12 4l9 7M5 10v10h14V10M10 20v-6h4v6",
  image: "M4 5h16v14H4zM4 16l5-5 4 4 2-2 5 5M15.5 9.5h.01",
  users: "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM2.5 20c0-3.6 2.9-6 6.5-6s6.5 2.4 6.5 6M16 4.5a3.5 3.5 0 0 1 0 6.5M18 14.5c2 .7 3.5 2.6 3.5 5.5",
  clipboard: "M8 4h8v3H8zM6 5.5H5v15h14v-15h-1M9 12l2 2 4-4M9 17h6",
  chat: "M4 5h16v11H9l-5 4z",
  bookmark: "M6 3h12v18l-6-4-6 4z",
  file: "M6 3h8l4 4v14H6zM14 3v4h4M9 12h6M9 16h6",
  shield: "M12 3 5 6v5c0 4.5 3 8 7 10 4-2 7-5.5 7-10V6z",
  receipt: "M6 3h12v18l-2-1.5-2 1.5-2-1.5-2 1.5-2-1.5L6 21zM9 8h6M9 12h6M9 16h3",
  bolt: "M13 3 5 14h6l-1 7 8-11h-6z",
  pin: "M12 21s-7-6.2-7-11.5a7 7 0 0 1 14 0C19 14.8 12 21 12 21zM12 12a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z",
  car: "M5 16V11l2-5h10l2 5v5M3 16h18M7 16v3M17 16v3M7.5 13h.01M16.5 13h.01",
  laundry: "M5 3h14v18H5zM5 7h14M8 5h.01M12 15m-4 0a4 4 0 1 0 8 0 4 4 0 1 0-8 0",
  paw: "M12 20c-3 0-5-1.6-5-3.5S9.2 12 12 12s5 2.6 5 4.5S15 20 12 20zM6 11a1.8 1.8 0 1 0 0-3.6A1.8 1.8 0 0 0 6 11zM18 11a1.8 1.8 0 1 0 0-3.6 1.8 1.8 0 0 0 0 3.6zM9.5 7.5a1.8 1.8 0 1 0 0-3.6 1.8 1.8 0 0 0 0 3.6zM14.5 7.5a1.8 1.8 0 1 0 0-3.6 1.8 1.8 0 0 0 0 3.6z",
  sofa: "M4 11V8a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v3M3 11h3v4h12v-4h3v6H3zM5 17v2M19 17v2",
  sparkle: "M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8zM19 16l.7 1.8 1.8.7-1.8.7L19 21l-.7-1.8-1.8-.7 1.8-.7z",
  moon: "M20 14.5A8 8 0 1 1 9.5 4 6.5 6.5 0 0 0 20 14.5z",
  smoke: "M3 15h13v3H3zM19 15v3M4 4l16 16M17 6c1.5 1 1.5 3 0 4",
  guest: "M10 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM3.5 20c0-3.6 2.9-6 6.5-6 1.5 0 2.9.4 4 1.2M18 14v6M15 17h6",
  list: "M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01",
  clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l3 2",
  phone: "M5 4h4l2 5-2.5 1.5a11 11 0 0 0 5 5L15 13l5 2v4a1 1 0 0 1-1 1A16 16 0 0 1 4 5a1 1 0 0 1 1-1z",
  card: "M3 6h18v12H3zM3 10h18M7 15h3",
  check: "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM3 20c0-3.6 2.7-6 6-6 1.3 0 2.5.3 3.5.9M15 18l2 2 4-4",
  key: "M8 15a4 4 0 1 1 0-8 4 4 0 0 1 0 8zM12 11h9M18 11v3M15 11v2",
  door: "M6 21V4h10v17M4 21h16M13 12h.01",
  dots: "M7 12h.01M12 12h.01M17 12h.01",
};

export function Icon({ name, className = "icon" }: { name: string; className?: string }) {
  return (
    <svg className={className} viewBox="0 0 24 24" aria-hidden="true">
      <path d={PATHS[name] ?? PATHS.dots} />
    </svg>
  );
}
