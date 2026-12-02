# Phone-first outreach (voice agent)

When an inquiry includes a US phone number, LeadPulse calls the prospect before sending any
email. An automated agent reads the handbook answers it found (with section and page), tells the
caller which questions went to the manager, and takes spoken follow-up questions. Follow-ups go
through the same `analyze` rules as email: an answer is a handbook quote with a citation, and rent
exceptions or uncovered questions are flagged for review. After the call, the prospect gets a recap
email and the manager summary includes the call transcript and every flagged question.

## Flow

```
 inquiry with phone ──▶ worker: analyze ──▶ PLACING ──Twilio REST──▶ DIALING (state CALLING)
                                                                         │
             Twilio ── POST /voice/answer ──▶ leadpulse-voice: greeting + cited answers + <Gather>
             Twilio ── POST /voice/turn   ──▶ analyze(spoken question) → answer or flag, up to 4 turns
             Twilio ── POST /voice/status ──▶ call ended → outbox = pending → Pub/Sub → worker
                                                                         │
                         worker: recap email to prospect + manager summary (transcript, Review: …)
                         state ESCALATED if anything was flagged, else ANSWERED
```

- **Speech** is Twilio's: `<Gather input="speech">` for recognition and `<Say>` (Amazon Polly
  voice) for speech. The model only reasons over text, so no audio bridge is needed. A
  fully conversational agent over Twilio Media Streams (for example Gemini Live) is future work.
- **At most one call.** `call.status = PLACING` is stored before dialing. A worker that finds
  `PLACING` (its predecessor crashed mid-dial) does not redial; it marks the call `UNKNOWN` and
  falls back to email. A duplicate Pub/Sub delivery while `CALLING` is a no-op.
- **No answer, busy or failed** calls fall back to the normal email reply.
- **Allowlist.** Only numbers in `VOICE_ALLOWED_NUMBERS` are called (a Twilio trial can only reach
  verified numbers anyway).
- **Webhook security.** `leadpulse-voice` is the only public service, because Twilio cannot send a
  Google identity token. Every request must carry a valid `X-Twilio-Signature` (HMAC-SHA1 with the
  auth token over the URL and form fields) or it gets HTTP 403. It serves only `/voice/*` and
  `/health`.

## Settings

| Variable | Purpose |
|---|---|
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER` | Twilio account and caller ID |
| `VOICE_BASE_URL` | Public URL of the voice service (Terraform derives it) |
| `VOICE_ALLOWED_NUMBERS` | Comma-separated E.164 numbers the agent may call |

On Cloud Run, the token lives in Secret Manager and is mounted into the worker and voice services.
With no Twilio secret, Terraform deploys exactly the earlier two services and nothing calls.

## Deploy

```bash
printf '%s' "$TWILIO_AUTH_TOKEN" | gcloud secrets create twilio-auth-token --data-file=- --project leadpulse-cu
cd infra/application
terraform apply -var "image=$IMAGE" -var "operator_member=user:YOUR_EMAIL" \
  -var "twilio_secret=twilio-auth-token" -var "twilio_account_sid=AC..." \
  -var "twilio_from_number=+1..." -var "voice_allowed_numbers=+1YOURCELL" \
  -var "voice_min_instances=1"
```

Set `voice_min_instances=0` again after recording to stop paying for an idle instance.

## Demo script

1. Submit an inquiry that includes your verified cell number, for example:
   "Hi, my name is Dana. Can I bring my indoor cat? Is parking included? Would the owner
   consider a lower rent? You can reach me at 303-555-0123."
2. Your phone rings within a few seconds (after Twilio's trial notice). The agent cites the cat
   and parking pages and says the rent question went to the manager.
3. Ask a follow-up, such as "Is there a gym?" or "Can you waive the deposit?", then say "no thanks".
4. Show the inquiry in the console: state `ESCALATED`, the call transcript, and the manager
   summary listing every `Review:` item.
