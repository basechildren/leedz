# Talk to an agent: the Gemini Live voice agent

When an inquiry gives a phone number, or is sent from the console with **Talk to an agent first**,
LeadPulse offers a live voice conversation before any email goes out. The conversation runs in the
browser: the console streams the microphone to the API over a WebSocket, and the API bridges it to
**Gemini Live** (native audio on Vertex AI). The model hears the prospect and speaks directly, with
no separate speech-to-text or text-to-speech. It may state policy only from what its tools return,
so a spoken answer follows the same rules as an emailed one. Afterwards the prospect gets a recap
email, and the manager summary contains the full transcript and every flagged question.

## Flow

```
 inquiry (phone or talk) ─▶ worker: analyze ─▶ call.status = RINGING, state CALLING
                                                            │
 console: call orb opens ─ Answer ─▶ WebSocket /api/inquiries/{id}/talk (API)
   mic 16 kHz PCM ──────────────▶ Gemini Live session ── tools ├ search_handbook → Workflow.analyze()
   speaker 24 kHz PCM ◀──────────                             ├ record_details, request_tour
                                                              ├ flag_for_manager
                                                              └ end_call
 session ends ─▶ transcript + flags saved ─▶ outbox = pending ─▶ worker: recap email + manager summary
 nobody answers (VOICE_RING_SECONDS) or Decline ─▶ the normal email reply
```

- **Tools, not knowledge.** `search_handbook(question)` runs the same analysis as email: property
  details, BM25 retrieval over the lease, the citation check and the escalation rules. It returns a
  quote with its source, or tells the model the question was flagged. `record_details` saves what
  the prospect says about themselves (move-in, budget, occupants, pets, notes) and `request_tour`
  records the time they prefer; both appear in the manager summary. `flag_for_manager` records
  negotiation, requests for a person and anything unanswered. `end_call` closes the session after
  a goodbye.
- **Escalation stays in code.** When the session ends, any prospect sentence that matches the
  rent-exception rule is flagged even if the model forgot to call `flag_for_manager`.
- **Barge-in.** When the prospect talks over the agent, Gemini sends `interrupted` and the console
  drops queued audio. Turn detection waits about 0.9 s of silence, parallel function calls are
  answered in one batch so the agent speaks once, and repeated calls reuse the first result.
- **One session per inquiry.** The WebSocket claims the inquiry (answered, `IN_PROGRESS`) in one
  atomic write, so a second tab is refused. The console's orb follows the session through
  `call.activity` (agent, caller, processing) and the live trace shows the agent stage.
- **Limits.** `VOICE_MAX_CALL_SECONDS` (default 540; a Gemini Live connection lasts about 10
  minutes) ends a session. A minute before, a system note asks the agent to finish, hand anything
  open to the manager and say goodbye; it is sent between turns so it never cuts the agent off.
  A Live `go_away` triggers the same wrap-up, and context-window compression keeps a long session
  inside the model's context. An unanswered session falls back to email after
  `VOICE_RING_SECONDS` (default 60), checked by `/ops/sweep`; an answered one whose server went
  away is closed two minutes after the cap.

Audio formats: Gemini Live takes 16 kHz 16-bit mono PCM and returns 24 kHz. The console captures
at 16 kHz with an AudioWorklet and schedules 24 kHz buffers for playback
([agent.ts](../console/src/agent.ts)).

## Run it locally

Gemini Live runs on Vertex AI, so the API needs Application Default Credentials
(`gcloud auth application-default login`). That spends Vertex AI credits, so plain `make up`
keeps it off.

1. `make voice-up` (the full local stack with `VOICE_MODE=browser` on the API and workers, and
   your credentials mounted into the API); `make voice-down` turns it off again.
2. In the console (<http://127.0.0.1:8010>), choose **New inquiry**, tick **Talk to an agent
   first** (or put a phone number in the message) and send it.
3. The call orb opens. Choose **Answer** and allow the microphone (headphones avoid echo).
4. Ask follow-ups ("Is parking included?", "Can you waive the deposit?"), then say goodbye.
5. The inquiry shows the transcript, and Mailpit (<http://127.0.0.1:8025>) shows the recap and
   the manager summary with every flagged item.

## Settings

| Variable | Purpose |
|---|---|
| `VOICE_MODE` | `browser` (inquiries with a phone number or `talk` wait for a session) or `off` (default). Set it on the API and the worker. |
| `VOICE_MODEL` | Default `gemini-live-2.5-flash-native-audio` |
| `VOICE_PROJECT`, `VOICE_LOCATION` | Vertex AI project and region for Gemini Live (default: `GOOGLE_CLOUD_PROJECT`, `us-central1`) |
| `VOICE_NAME` | Optional prebuilt voice, e.g. `Aoede` |
| `VOICE_RING_SECONDS` | How long an inquiry waits for someone to answer (default 60) |
| `VOICE_MAX_CALL_SECONDS` | Session length cap, 60 to 570 (default 540) |

## In the cloud

There is no extra service. The console is served by the private API through
`gcloud run services proxy`, and the WebSocket goes through the same proxy and the same IAM check.
The API needs `roles/aiplatform.user`, a request timeout of 900 s (a session holds one request), and
`VOICE_MODE=browser`; the worker needs `VOICE_MODE=browser`. With Terraform, set
`-var talk_to_agent=true`. The gcloud commands are in
[manual-setup.md](../infra/manual-setup.md#talk-to-an-agent).

## Cost

Gemini Live is billed per token: audio input $3 and audio output $12 per million tokens at list
prices on 2026-12-03, about 25 tokens a second of audio, so a 3-minute session costs on the order
of $0.10. There is no telephony cost.
