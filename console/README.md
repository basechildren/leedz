# LeadPulse console

React + TypeScript single-page console for submitting rental inquiries and watching them move
through the workflow. It talks to the FastAPI service under `/api`.

```bash
pnpm install --frozen-lockfile
pnpm run build   # output in dist/, served by the API at http://127.0.0.1:8010
pnpm run dev     # Vite dev server; proxies /api and /ops to 127.0.0.1:8010
pnpm run lint    # oxlint
```

See the repository root `README.md` for the full project.
