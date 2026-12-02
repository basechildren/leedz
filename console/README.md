# LeadPulse console

React + TypeScript single-page console for submitting rental inquiries and watching them move
through the workflow. It talks to the FastAPI service under `/api`; in production the built files
are bundled into the Docker image and served by the API.

```
src/
  main.tsx                    entry point, loads styles.css
  App.tsx                     top bar, views (Inbox, Documents, Status), polling, submit/replay
  api.ts                      fetch wrapper for the JSON API
  usePoll.ts                  run a request now and every N ms
  types.ts                    API response types
  format.ts                   labels and time formatting
  styles.css                  the one stylesheet (tokens, then components)
  components/
    InquiryList.tsx           left list: sender, property, state, time
    InquiryDetail.tsx         message, Answered, Needs manager, Pipeline, Deliveries, Details
    Timeline.tsx              received → dispatched → claimed → completed
    NewInquiryDialog.tsx      modal form with persona quick-fills
    StatusPage.tsx            banner, grouped services with history bars, incidents
    StatusPill.tsx            the small status pill in the top bar
    DocumentList.tsx          each property's lease packet
    StatusBadge.tsx           inquiry state label
```

From the repository root, `make ui` installs and builds. Inside `console/`:

```bash
pnpm install --frozen-lockfile
pnpm run build   # output in dist/, served by the API at http://127.0.0.1:8010
pnpm run dev     # Vite dev server; proxies /api and /ops to 127.0.0.1:8010
pnpm run lint    # oxlint
```

## Design rules

Taken from Material 3, Apple's Human Interface Guidelines and admin consoles such as Google Cloud
console, Stripe and public status pages:

1. One accent, the logo blue `#1578B1`, for the primary button, links, the active tab and the
   selected row. Green, amber and red appear only to mean status.
2. The system font stack at 13/14/16/20/28 px, regular and medium weights, sentence case. No
   all-caps labels or letter-spaced headings.
3. White surfaces structured with 1 px hairlines on an 8 px grid; no cards, gradients or shadows
   (the dialog's single shadow is the exception, to separate it from the page).
4. A slim 56 px app bar: logo, tabs, a quiet status line and one primary action.
5. Lists are rows: a primary line, a secondary line, and at most one small status chip.
6. The status page reads top to bottom: one overall line, then each service with a dot, a thin
   history bar and uptime on the right, then incidents as a plain dated list.
7. Short, plain microcopy; no decorative icons, emoji or explanatory filler.
8. Motion limited to 150 ms hover and focus transitions; every control has a visible focus ring
   and text meets WCAG AA contrast.

The inbox panes scroll independently below the app bar; Status and Documents scroll as one page.
Brand images in `public/brand/` are cut from `documents/brand/leadpulse-logo.jpg` by
`make brand`.
