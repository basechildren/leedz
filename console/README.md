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
