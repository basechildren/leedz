# LeadPulse console

React + TypeScript single-page console for submitting rental inquiries and watching them move
through the workflow. It talks to the FastAPI service under `/api`; in production the built files
are bundled into the Docker image and served by the API.

```
src/
  main.tsx                    entry point, loads styles.css
  App.tsx                     left sidebar, views (Inbox, Properties, Status, Load test), polling
  agent.ts                    Talk to an agent: microphone to the API's Gemini Live WebSocket, and playback
  api.ts                      fetch wrapper for the JSON API
  usePoll.ts                  run a request now and every N ms
  types.ts                    API response types
  format.ts                   labels and time formatting
  trace.ts                    an inquiry's stages (API, Pub/Sub, worker, agent, email) from its record
  styles.css                  stylesheet entry point, importing styles/base|inbox|properties|system|call.css
  components/
    InquiryList.tsx           search, state filters, rows: sender, property, state, preview
    InquiryDetail.tsx         Needs your answer first, then message, answers, conversation, emails, behind the scenes
    FollowUpForm.tsx          manager answers to open questions and follow-up email history
    AnswerSuggestion.tsx      proposes which Property details field a manager's answer fits
    CallbackNotice.tsx        callback request notice and "Mark as called back" control
    PropertyProfiles.tsx      property details editor shell, Fair Housing warnings, photo actions
    profile/Sections.tsx      rooms, tenant notes, open units, photo gallery, Q&A, lease documents
    profile/types.ts          profile view types and field-to-icon mapping (`iconFor`)
    icons.tsx                 `lucide-react` icon wrapper for Properties
    Timeline.tsx              received → dispatched → claimed → completed
    NewInquiryDialog.tsx      modal form with persona quick-fills
    StatusPage.tsx            banner, grouped services with history bars, incidents
    CallStage.tsx             full-screen Talk to an agent view (Answer, Decline, Hang up; dark/light) and its pill
    Orb.tsx                   WebGL 3D Fibonacci particle orb and Gemini gradient stage backdrop
    orbShaders.ts             GLSL shaders, Fibonacci sphere geometry, and 3D drift math
    LoadTestPage.tsx          load-test runs; CompareRuns.tsx compares them
    CostPanel.tsx             estimated cost by service: this run, live, and all runs (prices in src/leadpulse/cost.py)
    SystemMap.tsx             live architecture map at the top of Load test (icons in public/icons/);
                              traces one inquiry stage by stage after New inquiry or "Trace on system map"
    StatusBadge.tsx           inquiry state label
```

From the repository root, `make ui` installs and builds. Inside `console/`:

```bash
pnpm install --frozen-lockfile
pnpm run build   # output in dist/, served by the API at http://127.0.0.1:8010
pnpm run dev     # Vite dev server; proxies /api and /ops to 127.0.0.1:8010 (LEADPULSE_API overrides)
pnpm run lint    # oxlint
```

## Design rules

Taken from Material 3, Apple's Human Interface Guidelines and admin consoles such as Google Cloud
console, Stripe and public status pages:

1. One accent, the logo blue `#1578B1`, for the primary button, links, the active view and the
   selected row. Green, amber and red appear only to mean status.
2. The system font stack at 13/14/16/20/28 px, regular and medium weights, sentence case. No
   all-caps labels or letter-spaced headings.
3. White surfaces structured with 1 px hairlines on an 8 px grid; no cards, gradients or shadows
   (the dialog's single shadow is the exception, to separate it from the page).
4. A left sidebar: logo, one primary action, the views in two groups (Leasing: Inbox and
   Properties; System: Status and Load test) and the environment at the foot. Below 760 px it
   becomes a bar across the top.
5. Lists are rows: a primary line, a secondary line, and at most one small status chip.
6. The status page reads top to bottom: one overall line, then each service with a dot, a thin
   history bar and uptime on the right, then incidents as a plain dated list.
7. Short, plain microcopy; no decorative icons, emoji or explanatory filler.
8. Motion limited to 150 ms hover and focus transitions; every control has a visible focus ring
   and text meets WCAG AA contrast.

The one exception to rules 1, 3 and 8 is the Talk to an agent view: while a session waits or runs it covers
the screen in an animated Gemini gradient surface (dark by default, with a light/dark toggle),
and minimizes to a pill in the corner.

The inbox panes scroll independently; Properties, Status and Load test scroll as one page.
Brand images in `public/brand/` are cut from `documents/brand/leadpulse-logo.jpg` by
`make brand`.
