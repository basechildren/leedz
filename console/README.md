# LeadPulse console

React + TypeScript single-page console for submitting rental inquiries and watching them move
through the workflow. It talks to the FastAPI service under `/api`; in production the built files
are bundled into the Docker image and served by the API.

```
src/
  main.tsx                     entry point, loads styles.css
  App.tsx                      page shell: header, polling, filters, new-inquiry dialog
  api.ts                       fetch wrapper for the JSON API
  types.ts                     API response types
  format.ts                    status labels and time formatting
  styles.css                   the one stylesheet (base elements, then components)
  components/
    InquiryDetail.tsx          answers, citations, review list, delivery history, replay
    HandbookList.tsx           links to the property handbook PDFs
    StatusBadge.tsx            coloured workflow state label
```

From the repository root, `make ui` installs and builds. Inside `console/`:

```bash
pnpm install --frozen-lockfile
pnpm run build   # output in dist/, served by the API at http://127.0.0.1:8010
pnpm run dev     # Vite dev server; proxies /api and /ops to 127.0.0.1:8010
pnpm run lint    # oxlint
```
