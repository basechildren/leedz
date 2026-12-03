# Phone-first outreach: the Gemini Live voice agent

When an inquiry includes a US phone number, LeadPulse calls the prospect before sending any
email. The voice and the intelligence on the call are **Gemini Live** (native audio on Vertex AI):
the model hears the caller and speaks directly, with no separate speech-to-text or text-to-speech.
It may state policy only from what its tools return, so a spoken answer follows the same rules as
an emailed one. After the call, the prospect gets a recap email and the manager summary contains
the full transcript and every flagged question.

## Flow

```
 inquiry with phone ─▶ worker: analyze ─▶ call.status = PLACING ─▶ dial ─▶ state CALLING
                                                                             │
 caller audio ◀──────────── leadpulse-voice (WebSocket bridge) ◀──── Gemini Live session
   (Twilio Media Stream, or the browser phone locally)                      │ tools
                                                                            ├ search_handbook → analyze()
                                                                            ├ record_details, request_tour
                                                                            ├ flag_for_manager
                                                                            └ end_call
 call ends ─▶ transcript + flags saved ─▶ outbox = pending ─▶ worker: recap email + manager summary
```

- **Tools, not knowledge.** `search_handbook(question)` runs `analyze`: BM25 retrieval, the
  coverage check (or Gemini citation check) and the rent-exception rule. It returns a quote with
  document and page, or tells the model the question was flagged. `flag_for_manager` records
  tours, discounts and anything else a person must handle. `end_call` hangs up after a goodbye.
- **Escalation stays in code.** When the call ends, any caller sentence that matches the
  rent-exception rule is flagged even if the model forgot to call `flag_for_manager`.
- **Barge-in.** When the caller talks over the agent, Gemini sends `interrupted`, and the bridge
  drops queued audio (browser: stop buffers; Twilio: `clear`). Turn detection waits ~0.9 s of
  silence so a mid-sentence pause doesn't start a second, overlapping answer, and repeated tool
  calls for the same question reuse the first result.
- **At most one call.** `PLACING` is stored before dialing; a worker that finds `PLACING` never
  redials and falls back to email. Duplicate Pub/Sub deliveries while `CALLING` do nothing.
  No answer, busy or failed calls fall back to the normal email reply.
- **Longer conversations.** `record_details` saves what the caller says about themselves
  (move-in, budget, occupants, pets, other notes) and `request_tour` records the day and time they
  prefer; both appear in the manager summary ("Learned on the call", "Tour requested ... to
  confirm"). The agent asks for missing details with open questions, searches each part of a
  multi-part question separately, and flags negotiation (rent, discounts, deposit waivers),
  photos, questions about other tenants and requests for a person without committing to
  anything. Function calls that arrive together are answered in one batch, so the agent speaks
  once rather than once per answer; repeated calls (case and punctuation ignored) reuse the first
  result, and a tool that fails returns an error the agent can recover from instead of dropping
  the call.
- **Limits.** `VOICE_MAX_CALL_SECONDS` (default 540, 9 minutes; Twilio's trial caps calls at 10
  and a Gemini Live connection lasts about 10) ends the call. A minute before that, a system note
  asks the agent to finish its answer, hand anything open to the manager and say goodbye; it is
  sent between turns so it never cuts the agent off. A Live `go_away` (the server closing the
  connection early) triggers the same wrap-up. Context-window compression (a sliding window)
  keeps a long call from outgrowing the model's context; the email, rules and earlier answers
  stay in the system instruction. The line also closes 10 s after `end_call` if the goodbye
  never arrives.
- **Numbers that are not allowed.** In Twilio mode only `VOICE_ALLOWED_NUMBERS` are dialed. Any
  other number gets the normal email reply, and the manager summary says
  `Phone call to +1...: NOT_CALLED (number not on VOICE_ALLOWED_NUMBERS)`.

Audio formats: Gemini Live takes 16 kHz 16-bit mono PCM and returns 24 kHz. The browser phone
captures at 16 kHz with an AudioWorklet and plays 24 kHz buffers. Twilio Media Streams carry 8 kHz
G.711 mu-law, which `live.py` converts with NumPy (Python 3.13 removed `audioop`).

## Run it locally (no Twilio)

`VOICE_MODE=simulated` makes the worker "dial" without Twilio, and the `voice` service serves a
browser phone at <http://127.0.0.1:8030>. Answering connects your mic and speaker to the same
Gemini Live agent a phone call reaches. Twilio is never contacted. Gemini Live does run on
Vertex AI, so the voice container needs Application Default Credentials
(`gcloud auth application-default login`), mounted read-only by docker compose. Because that
spends Vertex AI credits, the `voice` service sits behind a compose profile: plain `make up`
never starts it and leaves `VOICE_MODE=off` on the workers.

1. `make voice-up` (the full local stack plus the `voice` service, workers in simulated mode);
   `make voice-down` stops it and turns simulated calling off again.
2. Submit an inquiry with a number in the console (<http://127.0.0.1:8010>), e.g.
   "Hi, my name is Dana. Can I bring my indoor cat? Is parking included? Would the owner consider a
   lower rent? Call me at 303-555-0123."
3. Open <http://127.0.0.1:8030>, click **Answer** (allow the microphone; headphones avoid echo).
4. Ask follow-ups ("Is there a gym?", "Can you waive the deposit?"), then say goodbye.
5. Back in the console: state `ESCALATED`, and the manager summary with the transcript and every
   `Review:` item. Mailpit (<http://127.0.0.1:8025>) shows both emails.

An unanswered simulated call counts as no-answer after `VOICE_RING_SECONDS` (default 60) and the
inquiry falls back to email.

## Settings

| Variable | Purpose |
|---|---|
| `VOICE_MODE` | `twilio` (default; needs the Twilio settings), `simulated`, or `off` |
| `VOICE_ENGINE` | `live` (Gemini Live, default) or `gather` (the earlier Twilio speech flow) |
| `VOICE_MODEL` | Default `gemini-live-2.5-flash-native-audio` (`gemini-3.8-live` also works) |
| `VOICE_PROJECT`, `VOICE_LOCATION` | Vertex AI project and region for Gemini Live |
| `VOICE_NAME` | Optional prebuilt voice, e.g. `Aoede` |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER` | Twilio account and caller ID |
| `VOICE_BASE_URL` | Public URL of the voice service (Terraform derives it) |
| `VOICE_ALLOWED_NUMBERS` | Comma-separated E.164 numbers the agent may call (Twilio mode) |
| `VOICE_MAX_CALL_SECONDS` | Call length cap, 60 to 570 (default 540); the agent wraps up a minute before |

## Deploy (real phone calls)

`leadpulse-voice` is the only public service, because Twilio cannot send a Google identity token.
`/voice/answer` and `/voice/status` require a valid `X-Twilio-Signature`; `/voice/answer` issues a
one-time token that the Media Stream WebSocket (`/voice/stream`) must present. Its request timeout
is 900 s so a call can hold its WebSocket. The voice service account gets `roles/aiplatform.user`.

```bash
printf '%s' "$TWILIO_AUTH_TOKEN" | gcloud secrets create twilio-auth-token --data-file=- --project leadpulse-cu
cd infra/application
terraform apply -var "image=$IMAGE" -var "operator_member=user:YOUR_EMAIL" \
  -var "twilio_secret=twilio-auth-token" -var "twilio_account_sid=AC..." \
  -var "twilio_from_number=+1..." -var "voice_allowed_numbers=+1YOURCELL" \
  -var "voice_min_instances=1"
```

Set `voice_min_instances=0` again after recording to stop paying for an idle instance.

## Cost

Local runs use no Twilio minutes. Gemini Live is billed per audio token on Vertex AI. Third-party
calculators list $0.50 per million input tokens and $2.00 per million output tokens for
`gemini-live-2.5-flash-native-audio`, which is well under a cent per minute of conversation; check
the Vertex AI pricing page for the official rate.
