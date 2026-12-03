# Set up LeadPulse on Google Cloud with gcloud

This guide builds the same deployment as the Terraform in [`foundation`](foundation/main.tf) and
[`application`](application/main.tf), one `gcloud` command at a time. Every name, role and setting
below comes from that Terraform. Use either this guide or Terraform for a project, not both: Terraform
will try to recreate anything it did not create itself.

Each step has a **why**, the commands and a **check**. Steps marked **Exists in leadpulse-cu** were
already present in the course project when it was last inspected; run the check, and skip the
commands if the check passes.

## Prerequisites

- `gcloud` (tested with 594), Docker with `buildx`, and a clone of this repository on `main`.
- A Google account with Owner (or Editor plus Project IAM Admin) on the project, and billing enabled.
- Run every command from the repository root in **one** terminal, so the variables below stay set.

```bash
gcloud auth login
gcloud auth application-default login
gcloud config set project leadpulse-cu
```

Set these once. Change `OPERATOR` to your own account.

```bash
PROJECT_ID=leadpulse-cu
PROJECT_NUMBER=825143605547
REGION=us-central1
OPERATOR=user:you@example.com          # who may call the private API and open the console
WORKER_LIMIT=2                         # max worker instances: 1, 2, 4 or 8
MANAGER_EMAIL=manager@example.test

REPO=$REGION-docker.pkg.dev/$PROJECT_ID/leadpulse/app
BUCKET=$PROJECT_ID-handbooks-$PROJECT_NUMBER
SA=iam.gserviceaccount.com
API_SA=leadpulse-api@$PROJECT_ID.$SA
WORKER_SA=leadpulse-worker@$PROJECT_ID.$SA
TRIGGER_SA=leadpulse-trigger@$PROJECT_ID.$SA
VOICE_SA=leadpulse-voice@$PROJECT_ID.$SA
PUBSUB_AGENT=service-$PROJECT_NUMBER@gcp-sa-pubsub.$SA
```

Check that you are pointed at the right project (the number must match):

```bash
gcloud projects describe $PROJECT_ID --format='value(projectNumber)'
```

## 1. Enable the APIs

**Why:** every service below needs its API turned on first. **Exists in leadpulse-cu.**

```bash
gcloud services enable artifactregistry.googleapis.com cloudbuild.googleapis.com \
  run.googleapis.com firestore.googleapis.com pubsub.googleapis.com storage.googleapis.com \
  iam.googleapis.com cloudscheduler.googleapis.com logging.googleapis.com \
  aiplatform.googleapis.com secretmanager.googleapis.com
```

**Check:** 11 lines.

```bash
gcloud services list --enabled --format='value(config.name)' \
  | grep -E 'artifactregistry|cloudbuild|run\.|firestore|pubsub|storage\.|iam\.|cloudscheduler|logging|aiplatform|secretmanager'
```

## 2. Artifact Registry, then build and push the image

**Why:** Cloud Run pulls the container from here. One image runs the API, worker and voice
service; `ROLE` picks which. **The repository exists in leadpulse-cu; the image on Cloud Run is
old, so build a new one.**

```bash
gcloud artifacts repositories create leadpulse --repository-format=docker --location=$REGION
```

Build from `main` for `linux/amd64` (Cloud Run does not run arm64 images):

```bash
git switch main && git pull
gcloud auth configure-docker $REGION-docker.pkg.dev
TAG=$(git rev-parse --short HEAD)
docker build --platform linux/amd64 --build-arg GIT_SHA=$TAG -t "$REPO:$TAG" .
docker push "$REPO:$TAG"
DIGEST=$(gcloud artifacts docker images describe "$REPO:$TAG" --format='value(image_summary.digest)')
IMAGE="$REPO@$DIGEST"
echo "$IMAGE"
```

**Check:** the tag is listed, and `IMAGE` ends in `@sha256:` plus 64 hex characters.

```bash
gcloud artifacts docker tags list $REPO --filter="tag~$TAG"
```

Deploy by digest, not by tag, so a later push cannot change what is running.

## 3. Bucket and lease packets

**Why:** the worker reads each property's lease PDFs and `manifest.json` from Cloud Storage.
The packets go under a prefix made from their content hash, so a rebuilt packet gets a new path
and a running worker never sees half-old, half-new files. **The bucket exists in leadpulse-cu but
holds only the old `handbooks/` folder; upload the packets.**

```bash
gcloud storage buckets create gs://$BUCKET --location=$REGION \
  --uniform-bucket-level-access --public-access-prevention
```

Compute the same prefix Terraform uses (SHA-256 of the files' SHA-256s, sorted by path, first 12
characters), then upload:

```bash
HANDBOOK_PREFIX=packets/$(cd src/leadpulse/packets && for f in $(ls -d */* | LC_ALL=C sort); do
  shasum -a 256 "$f" | cut -c1-64; done | tr -d '\n' | shasum -a 256 | cut -c1-12)
echo "$HANDBOOK_PREFIX"    # packets/19d552edb31f for the packets on main today
gcloud storage cp --recursive src/leadpulse/packets/* gs://$BUCKET/$HANDBOOK_PREFIX/
```

**Check:** nine objects, three per property (`manifest.json` plus two PDFs).

```bash
gcloud storage ls --recursive gs://$BUCKET/$HANDBOOK_PREFIX/
```

Keep `HANDBOOK_PREFIX`; the services need it in step 7.

## 4. Firestore

**Why:** Firestore stores every inquiry and its outbox in one document, so acceptance and the
"publish this" marker are one transaction. **Exists in leadpulse-cu** (`(default)`, Native mode,
us-central1).

```bash
gcloud firestore databases create --database='(default)' --location=$REGION --type=firestore-native
```

**Check:** `type: FIRESTORE_NATIVE` and `locationId: us-central1`.

```bash
gcloud firestore databases describe --database='(default)'
```

The location of a Firestore database cannot be changed later.

## 5. Service accounts and IAM

**Why:** each service runs as its own account with only what it needs. `trigger` is the identity
Pub/Sub and Cloud Scheduler use to call the private services. **`leadpulse-api`, `-worker` and
`-trigger` exist in leadpulse-cu, with `datastore.user` on api and worker.**

```bash
for role in api worker trigger; do
  gcloud iam service-accounts create leadpulse-$role --display-name="LeadPulse $role"
done
```

Grant the roles:

```bash
for sa in $API_SA $WORKER_SA; do
  gcloud projects add-iam-policy-binding $PROJECT_ID --member=serviceAccount:$sa \
    --role=roles/datastore.user --condition=None
  gcloud storage buckets add-iam-policy-binding gs://$BUCKET --member=serviceAccount:$sa \
    --role=roles/storage.objectViewer
done
```

| Account | Role | On |
|---|---|---|
| api, worker | `roles/datastore.user` | project |
| api, worker | `roles/storage.objectViewer` | the bucket |
| api | `roles/pubsub.publisher` | topic `leadpulse-tasks` (step 6) |
| trigger | `roles/run.invoker` | api and worker services (step 7) |
| Pub/Sub service agent | `roles/iam.serviceAccountTokenCreator` | the trigger account (step 8) |

**Check:**

```bash
gcloud iam service-accounts list --filter='email~^leadpulse-' --format='value(email)'
gcloud projects get-iam-policy $PROJECT_ID --flatten=bindings[].members \
  --filter='bindings.members~leadpulse-' --format='table(bindings.role,bindings.members)'
gcloud storage buckets get-iam-policy gs://$BUCKET
```

## 6. Pub/Sub topics

**Why:** `leadpulse-tasks` carries one message per accepted inquiry to the workers. Messages
that fail 10 times go to `leadpulse-dead`, where `leadpulse-inspect` keeps them for you to read.
**Exists in leadpulse-cu**, with both subscriptions.

```bash
gcloud pubsub topics create leadpulse-tasks
gcloud pubsub topics create leadpulse-dead
gcloud pubsub subscriptions create leadpulse-inspect --topic=leadpulse-dead
gcloud pubsub topics add-iam-policy-binding leadpulse-tasks \
  --member=serviceAccount:$API_SA --role=roles/pubsub.publisher
```

**Check:**

```bash
gcloud pubsub topics list --format='value(name)'
gcloud pubsub topics get-iam-policy leadpulse-tasks
```

## 7. Cloud Run: api and worker

**Why:** the API takes inquiries and serves the console; the worker handles one Pub/Sub push at
a time. Both are private. **Both services exist in leadpulse-cu on an old image; these commands
replace their configuration and roll out the new image.**

The env file sets the same variables Terraform sets. `VOICE_MODE` must be `off` without the
voice service, because the code default is `twilio`.

```bash
write_env() {   # $1 = api | worker | voice
  cat > /tmp/leadpulse-$1.env.yaml <<EOF
ROLE: "$1"
PROFILE: "gcp"
GOOGLE_CLOUD_PROJECT: "$PROJECT_ID"
TASK_TOPIC: "leadpulse-tasks"
HANDBOOK_BUCKET: "$BUCKET"
HANDBOOK_PREFIX: "$HANDBOOK_PREFIX"
DELIVERY_MODE: "capture"
MANAGER_EMAIL: "$MANAGER_EMAIL"
LLM_BACKEND: "${LLM_BACKEND:-fake}"
GEMINI_MODEL: "${GEMINI_MODEL:-}"
VOICE_MODE: "${VOICE_MODE:-off}"
VOICE_ENGINE: "live"
VOICE_MODEL: "gemini-live-2.5-flash-native-audio"
VOICE_PROJECT: "$PROJECT_ID"
VOICE_BASE_URL: "${VOICE_BASE_URL:-}"
VOICE_ALLOWED_NUMBERS: "${VOICE_ALLOWED_NUMBERS:-}"
TWILIO_ACCOUNT_SID: "${TWILIO_ACCOUNT_SID:-}"
TWILIO_FROM_NUMBER: "${TWILIO_FROM_NUMBER:-}"
EOF
}
write_env api && write_env worker

gcloud run deploy leadpulse-api --image="$IMAGE" --region=$REGION \
  --service-account=$API_SA --no-allow-unauthenticated \
  --cpu=1 --memory=1Gi --timeout=100 --concurrency=20 --min-instances=0 --max-instances=2 \
  --env-vars-file=/tmp/leadpulse-api.env.yaml

gcloud run deploy leadpulse-worker --image="$IMAGE" --region=$REGION \
  --service-account=$WORKER_SA --no-allow-unauthenticated \
  --cpu=1 --memory=1Gi --timeout=100 --concurrency=1 --min-instances=0 --max-instances=$WORKER_LIMIT \
  --env-vars-file=/tmp/leadpulse-worker.env.yaml
```

Give `trigger` and you the right to call them:

```bash
for svc in leadpulse-api leadpulse-worker; do
  gcloud run services add-iam-policy-binding $svc --region=$REGION \
    --member=serviceAccount:$TRIGGER_SA --role=roles/run.invoker
done
gcloud run services add-iam-policy-binding leadpulse-api --region=$REGION \
  --member=$OPERATOR --role=roles/run.invoker

API_URL=$(gcloud run services describe leadpulse-api --region=$REGION --format='value(status.url)')
WORKER_URL=$(gcloud run services describe leadpulse-worker --region=$REGION --format='value(status.url)')
```

**Check:** both return JSON with `"ok"`; without the token they return 403.

```bash
curl -s -H "Authorization: Bearer $(gcloud auth print-identity-token)" "$API_URL/health"
curl -s -o /dev/null -w '%{http_code}\n' "$API_URL/health"     # 403
gcloud run services describe leadpulse-worker --region=$REGION \
  --format='value(spec.template.spec.containers[0].image)'     # the new digest
```

## 8. Push subscription to the worker

**Why:** Pub/Sub pushes each task to `$WORKER_URL/tasks` with an OIDC token signed for the
`trigger` account, so the private worker accepts it. It needs the worker URL, so it comes after
step 7. **Exists in leadpulse-cu**, along with the service agent's grants.

The Pub/Sub service agent must exist before it can be granted roles. In a new project, create it
with `gcloud beta services identity create --service=pubsub.googleapis.com` (needs the `beta`
component).

```bash
gcloud iam service-accounts add-iam-policy-binding $TRIGGER_SA \
  --member=serviceAccount:$PUBSUB_AGENT --role=roles/iam.serviceAccountTokenCreator
gcloud pubsub topics add-iam-policy-binding leadpulse-dead \
  --member=serviceAccount:$PUBSUB_AGENT --role=roles/pubsub.publisher

gcloud pubsub subscriptions create leadpulse-worker --topic=leadpulse-tasks \
  --ack-deadline=110 \
  --push-endpoint="$WORKER_URL/tasks" \
  --push-auth-service-account=$TRIGGER_SA --push-auth-token-audience="$WORKER_URL" \
  --dead-letter-topic=leadpulse-dead --max-delivery-attempts=10 \
  --min-retry-delay=10s --max-retry-delay=120s

gcloud pubsub subscriptions add-iam-policy-binding leadpulse-worker \
  --member=serviceAccount:$PUBSUB_AGENT --role=roles/pubsub.subscriber
```

If the subscription already exists and the worker URL changed, update it instead:

```bash
gcloud pubsub subscriptions update leadpulse-worker --push-endpoint="$WORKER_URL/tasks" \
  --push-auth-service-account=$TRIGGER_SA --push-auth-token-audience="$WORKER_URL"
```

**Check:** the endpoint is `$WORKER_URL/tasks` and `maxDeliveryAttempts: 10`.

```bash
gcloud pubsub subscriptions describe leadpulse-worker
```

## 9. Scheduler sweep

**Why:** once a minute the sweep republishes any inquiry whose publish was lost or whose worker
lease expired. **Exists in leadpulse-cu.**

```bash
gcloud scheduler jobs create http leadpulse-sweep --location=$REGION \
  --schedule='* * * * *' --uri="$API_URL/ops/sweep" --http-method=POST \
  --oidc-service-account-email=$TRIGGER_SA --oidc-token-audience="$API_URL"
```

If it exists but points at an old URL, use `gcloud scheduler jobs update http` with the same flags.

**Check:** `state: ENABLED` and a recent `lastAttemptTime` with no error status.

```bash
gcloud scheduler jobs describe leadpulse-sweep --location=$REGION
```

## 10. Optional: Gemini extraction

**Why:** replaces the deterministic extractor with a Vertex AI model. **This spends credits.**
Not set up in leadpulse-cu.

```bash
gcloud projects add-iam-policy-binding $PROJECT_ID --member=serviceAccount:$WORKER_SA \
  --role=roles/aiplatform.user --condition=None
gcloud run services update leadpulse-worker --region=$REGION \
  --update-env-vars=LLM_BACKEND=gemini,GEMINI_MODEL=gemini-3.1-flash-lite
```

**Check:** submit an inquiry (smoke test below) and look for the model in the worker log.
To turn it off: `--update-env-vars=LLM_BACKEND=fake`.

## 11. Optional: voice callbacks over Twilio

**Why:** an inquiry with a phone number gets a call first; the agent answers from the lease on the
call. **Uses Gemini Live (credits) and Twilio balance. None of this exists in leadpulse-cu.**

1. **Twilio console:** on a trial account, add your cell under *Phone Numbers → Verified Caller
   IDs*. A trial can only call verified numbers, and each call is capped at 10 minutes.

2. **Variables** (never echo the token):

   ```bash
   read -s TWILIO_AUTH_TOKEN                      # paste, then Enter
   TWILIO_ACCOUNT_SID=ACxxxxxxxxxxxxxxxx
   TWILIO_FROM_NUMBER=+1xxxxxxxxxx                # your Twilio number
   VOICE_ALLOWED_NUMBERS=+1xxxxxxxxxx             # your verified cell; comma-separated for more
   VOICE_MIN_INSTANCES=0
   # Cloud Run's deterministic URL, known before the service exists:
   VOICE_BASE_URL=https://leadpulse-voice-$PROJECT_NUMBER.$REGION.run.app
   VOICE_MODE=twilio
   ```

3. **Secret:**

   ```bash
   printf '%s' "$TWILIO_AUTH_TOKEN" | gcloud secrets create twilio-auth-token \
     --replication-policy=automatic --data-file=-
   unset TWILIO_AUTH_TOKEN
   ```

4. **Voice account and roles.** The worker also reads the token, because it places the call.

   ```bash
   gcloud iam service-accounts create leadpulse-voice --display-name="LeadPulse voice"
   gcloud projects add-iam-policy-binding $PROJECT_ID --member=serviceAccount:$VOICE_SA \
     --role=roles/datastore.user --condition=None
   gcloud projects add-iam-policy-binding $PROJECT_ID --member=serviceAccount:$VOICE_SA \
     --role=roles/aiplatform.user --condition=None
   gcloud storage buckets add-iam-policy-binding gs://$BUCKET \
     --member=serviceAccount:$VOICE_SA --role=roles/storage.objectViewer
   gcloud pubsub topics add-iam-policy-binding leadpulse-tasks \
     --member=serviceAccount:$VOICE_SA --role=roles/pubsub.publisher
   for sa in $VOICE_SA $WORKER_SA; do
     gcloud secrets add-iam-policy-binding twilio-auth-token \
       --member=serviceAccount:$sa --role=roles/secretmanager.secretAccessor
   done
   ```

5. **Voice service.** It allows unauthenticated requests because Twilio cannot present a Google
   identity. The app rejects any webhook without a valid `X-Twilio-Signature` with 403, and the
   signature covers `VOICE_BASE_URL`, so that must be the exact URL Twilio calls. The 900 s timeout
   lets one call hold its media WebSocket.

   ```bash
   write_env voice
   gcloud run deploy leadpulse-voice --image="$IMAGE" --region=$REGION \
     --service-account=$VOICE_SA --allow-unauthenticated \
     --cpu=1 --memory=1Gi --timeout=900 --concurrency=20 \
     --min-instances=$VOICE_MIN_INSTANCES --max-instances=2 \
     --env-vars-file=/tmp/leadpulse-voice.env.yaml \
     --set-secrets=TWILIO_AUTH_TOKEN=twilio-auth-token:latest
   gcloud run services add-iam-policy-binding leadpulse-voice --region=$REGION \
     --member=serviceAccount:$TRIGGER_SA --role=roles/run.invoker
   ```

6. **Point the API and worker at it.** Terraform gives all services the same voice variables;
   only the worker and voice service get the token.

   ```bash
   write_env api && write_env worker
   gcloud run services update leadpulse-api --region=$REGION \
     --env-vars-file=/tmp/leadpulse-api.env.yaml
   gcloud run services update leadpulse-worker --region=$REGION \
     --env-vars-file=/tmp/leadpulse-worker.env.yaml \
     --update-secrets=TWILIO_AUTH_TOKEN=twilio-auth-token:latest
   ```

   `--env-vars-file` replaces all plain variables; secrets are kept separately and are not touched.

7. **Recording a demo:** set min instances to 1 so Twilio's webhooks never wait for a cold start,
   and set it back right after, since an idle instance is billed all the time.

   ```bash
   gcloud run services update leadpulse-voice --region=$REGION --min-instances=1
   gcloud run services update leadpulse-voice --region=$REGION --min-instances=0
   ```

**Check:** `/health` answers without a token, and a webhook without a signature gets 403.

```bash
curl -s "$VOICE_BASE_URL/health"
curl -s -o /dev/null -w '%{http_code}\n' -X POST "$VOICE_BASE_URL/voice/status"   # 403
```

### Untested: a live call from your laptop

This runs the voice service in the local Compose stack and exposes it to Twilio through a
Cloudflare quick tunnel. Firestore and Pub/Sub stay on the emulators; Gemini Live still runs on
Vertex AI with your application-default credentials, so it spends credits.

1. Start the tunnel and copy the `https://….trycloudflare.com` URL it prints. It changes every
   time the tunnel restarts.

   ```bash
   brew install cloudflared
   cloudflared tunnel --url http://localhost:8030
   ```

2. Add to `.env` (gitignored). `VOICE_BASE_URL` must match the tunnel URL exactly: `https`, no
   trailing slash. Twilio signs the URL it calls, and the app rebuilds that URL from this value.

   ```sh
   VOICE_MODE=twilio
   VOICE_BASE_URL=https://<random-words>.trycloudflare.com
   TWILIO_ACCOUNT_SID=ACxxxxxxxxxxxxxxxx
   TWILIO_AUTH_TOKEN=<token>
   TWILIO_FROM_NUMBER=+1xxxxxxxxxx
   VOICE_ALLOWED_NUMBERS=+1xxxxxxxxxx
   ```

3. Compose pins the voice container to `VOICE_MODE: simulated`. Override it with a
   `docker-compose.override.yaml` (gitignored; Compose loads it automatically):

   ```yaml
   services:
     voice:
       environment:
         VOICE_MODE: twilio
   ```

4. Start the stack with the voice profile. Do **not** use `make voice-up`; it forces
   `VOICE_MODE=simulated` on the workers.

   ```bash
   docker compose --profile voice up -d --build --remove-orphans
   ```

5. Submit an inquiry with your verified cell as the phone number. When the tunnel URL changes,
   update `VOICE_BASE_URL` and run step 4 again. Delete the override file afterwards so
   `make voice-up` goes back to the simulated phone.

## Smoke test

Submit the Aspen Court cat inquiry with an identity token:

```bash
TOKEN=$(gcloud auth print-identity-token)
curl -s -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -X POST "$API_URL/api/inquiries" \
  -d '{"property_id":"aspen-court","source_id":"manual-smoke-1","message":"Can I bring my indoor cat? Would the owner consider a lower rent?"}'
```

Copy the `id` from the response, then:

```bash
ID=<id>
curl -s -H "Authorization: Bearer $TOKEN" "$API_URL/api/inquiries/$ID"
```

Within a few seconds `state` is `ESCALATED`: the pet answer cites Aspen Court §14 Pets, and the
rent question goes to the manager. Posting the same body again returns the same `id`; the same
`source_id` with a different message returns 409.

**Firestore:** the document exists in `leadpulse_inquiries`.

```bash
curl -s -H "Authorization: Bearer $(gcloud auth print-access-token)" \
  "https://firestore.googleapis.com/v1/projects/$PROJECT_ID/databases/(default)/documents/leadpulse_inquiries/$ID" \
  | grep -m1 '"state"' -A2
```

**Logs:**

```bash
gcloud run services logs read leadpulse-api --region=$REGION --limit=20
gcloud run services logs read leadpulse-worker --region=$REGION --limit=20
gcloud pubsub subscriptions pull leadpulse-inspect --limit=5 --auto-ack   # dead letters, normally empty
```

**Console:** `gcloud run services proxy leadpulse-api --region=$REGION --port=8011`, then open
http://127.0.0.1:8011.

## Costs and turning things off

Cloud Run scales the api and worker to zero, so an idle deployment costs little. What still costs:

- The sweep calls the API every minute, which wakes an instance and reads Firestore.
- Images in Artifact Registry and objects in the bucket are billed for storage.
- `leadpulse-voice` with `--min-instances=1` is billed for the whole time it is set.
- Gemini and Gemini Live are billed per request; Twilio bills each call.

Pause, scale down and remove:

```bash
gcloud scheduler jobs pause leadpulse-sweep --location=$REGION                 # resume: jobs resume
gcloud run services update leadpulse-voice --region=$REGION --min-instances=0
gcloud run services delete leadpulse-voice --region=$REGION
gcloud run services delete leadpulse-worker --region=$REGION
gcloud run services delete leadpulse-api --region=$REGION
gcloud artifacts docker images delete "$IMAGE" --delete-tags
```

Firestore data stays until you delete it. Check Cloud Billing for the real charges.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Inquiries stay `RECEIVED`; worker log shows **403** on `POST /tasks` | The push lacks a valid identity. Check the subscription's `--push-auth-service-account` is `$TRIGGER_SA` and the audience is exactly `$WORKER_URL`; `trigger` has `roles/run.invoker` on `leadpulse-worker`; the Pub/Sub agent has `roles/iam.serviceAccountTokenCreator` on `trigger`. |
| Scheduler job fails with 401 or 403 | Same as above for `leadpulse-api`: OIDC account, audience `$API_URL`, invoker role. |
| Worker log: packet or `manifest.json` **not found** | `HANDBOOK_PREFIX` on the service does not match the folder in the bucket. Compare `gcloud storage ls gs://$BUCKET/packets/` with the env var, and redeploy with the right value. Also check `storage.objectViewer` on the bucket. |
| Worker log: **Permission denied** on `aiplatform` / Vertex AI | The worker (or voice) account lacks `roles/aiplatform.user`, or the API is off. Grant the role; it can take a minute to apply. |
| `curl` to the API returns 403 | You are not in `OPERATOR`, or the token is missing. Use `gcloud auth print-identity-token`. |
| Twilio webhooks get 403 | `VOICE_BASE_URL` differs from the URL Twilio called (scheme, host or a trailing slash). |
| `--allow-unauthenticated` is refused | An organization policy blocks `allUsers`. The voice service cannot work in that project. |
| `gcloud run deploy` fails with an exec format error | The image was built for arm64. Rebuild with `--platform linux/amd64`. |
