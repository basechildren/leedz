# Set up LeadPulse on Google Cloud with gcloud

This guide builds the same deployment as the Terraform in [`foundation`](foundation/main.tf) and
[`application`](application/main.tf), one `gcloud` command at a time. Every name, role and setting
below comes from that Terraform. Use either this guide or Terraform for a project, not both:
Terraform will try to recreate anything it did not create itself.

Each step says what the resource is, what LeadPulse uses it for and why it is configured that
way, then gives the commands and a **check** with the output to expect. Steps marked **Exists in
leadpulse-cu** were already present in the course project; run the check and skip the commands if
it passes. When you are done, [step 13](#13-verify-everything) runs one script that checks it all.

## How the pieces fit

```mermaid
flowchart LR
  user([Console / curl]) -->|POST /api/inquiries<br/>identity token| api[leadpulse-api<br/>Cloud Run, private]
  api -->|one transaction:<br/>inquiry + outbox| fs[(Firestore<br/>leadpulse_inquiries)]
  api -->|publish id| tasks{{Pub/Sub topic<br/>leadpulse-tasks}}
  tasks -->|push subscription leadpulse-worker<br/>OIDC token as leadpulse-trigger| worker[leadpulse-worker<br/>Cloud Run, private,<br/>1 request per instance]
  worker -->|claim with lease,<br/>write result + delivery records| fs
  worker -->|read lease packets| gcs[(Cloud Storage<br/>packets/&lt;hash&gt;/)]
  worker -.->|optional| gemini[Vertex AI Gemini]
  tasks -.->|after 10 failed deliveries| dead{{leadpulse-dead}} --> inspect[[leadpulse-inspect]]
  sched[Cloud Scheduler<br/>leadpulse-sweep, every minute] -->|POST /ops/sweep<br/>OIDC as leadpulse-trigger| api
  gmail([Gmail test inbox]) -.->|optional: users.watch| gevents{{leadpulse-gmail-events}} -.->|push, OIDC| api
  worker -.->|optional: call first| twilio[Twilio] <-->|signed webhooks + media stream| voice[leadpulse-voice<br/>Cloud Run, public]
  voice -.-> live[Gemini Live]
```

1. The API stores the inquiry and an outbox marker ("this still needs publishing") in one
   Firestore transaction, then publishes the inquiry id to `leadpulse-tasks` and marks the outbox
   done. If the publish is lost, the marker stays pending.
2. Pub/Sub pushes the id to the worker's `/tasks` endpoint with a signed token. The worker claims
   the inquiry (a lease plus a generation number), retrieves the matching lease clauses from the
   packet in Cloud Storage, writes the answers, and records both emails. With the default
   `DELIVERY_MODE=capture` the emails are stored on the inquiry, not sent.
3. Every minute Cloud Scheduler calls `/ops/sweep`, which republishes any inquiry whose outbox is
   still pending. Duplicates are harmless: a finished inquiry is a no-op and a live lease makes
   the second delivery back off.
4. A message that keeps failing is moved to `leadpulse-dead` after 10 attempts, so it stops
   retrying and you can read it from `leadpulse-inspect`.
5. Optional: with Gmail configured, a new email triggers a Gmail notification that Pub/Sub pushes
   to the API, which reads the new messages and stores them as inquiries (step 12).
6. Optional: with Twilio configured, an inquiry with a phone number is called first. The voice
   service answers Twilio's webhooks and runs the conversation on Gemini Live.

## Concepts you'll meet

- **Service account:** a Google identity for software, not a person. Each Cloud Run service runs
  as one, and IAM roles decide what that code may touch.
- **IAM binding:** "member X has role Y on resource Z". Roles can be granted on the project, a
  bucket, a topic, a secret or a single service, and the narrowest one that works is the right one.
- **Invoker (`roles/run.invoker`):** permission to call a private Cloud Run service. Without it,
  Cloud Run answers 403 before the request reaches the app.
- **OIDC push:** Pub/Sub and Cloud Scheduler can attach a Google-signed identity token to each
  request they send. Cloud Run checks the token's account (must be an invoker) and its audience
  (must be the service URL).
- **ADC (Application Default Credentials):** how Google client libraries find credentials. On
  Cloud Run it is the service's account; on your laptop it is what
  `gcloud auth application-default login` saved.
- **Outbox:** a field on the inquiry saying "publish still pending", written in the same
  transaction as the inquiry, so an accepted inquiry can never be silently dropped.
- **Dead-letter topic:** where Pub/Sub moves a message after too many failed deliveries, instead
  of retrying it forever.
- **Digest:** the `sha256:` content address of an image. A tag like `:main` can be moved; a
  digest cannot, so deploying by digest pins exactly what runs.

## Prerequisites

- `gcloud` (tested with 594), Docker with `buildx`, `jq`, and a clone of this repository on `main`.
- A Google account with Owner (or Editor plus Project IAM Admin) on the project, and billing enabled.
- Run every command from the repository root in **one** terminal, so the variables stay set.
- The command blocks contain no `#` comments, because interactive zsh (the macOS default) treats
  `#` as a literal unless `setopt interactivecomments` is on.

```bash
gcloud auth login
gcloud auth application-default login
gcloud config set project leadpulse-cu
```

`auth login` is for `gcloud` itself; `application-default login` is for code and tools on your
laptop that use the Google client libraries (ADC).

Set these once. `OPERATOR` is the account allowed to call the private API and open the console.
`WORKER_LIMIT` is the maximum number of worker instances (1, 2, 4 or 8). `MANAGER_EMAIL` is where
manager summaries go.

```bash
PROJECT_ID=leadpulse-cu
PROJECT_NUMBER=825143605547
REGION=us-central1
OPERATOR=user:you@example.com
WORKER_LIMIT=2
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

**Check:** prints `825143605547`. A different number means you are pointed at the wrong project.

```bash
gcloud projects describe $PROJECT_ID --format='value(projectNumber)'
```

## 1. Enable the APIs

**What:** each Google Cloud product has an API that must be switched on per project before
anything can be created in it. **Used for:** everything below; `aiplatform` only matters for
Gemini and `secretmanager` only for Gmail or Twilio. Enabling is free. **Exists in leadpulse-cu.**

```bash
gcloud services enable artifactregistry.googleapis.com cloudbuild.googleapis.com \
  run.googleapis.com firestore.googleapis.com pubsub.googleapis.com storage.googleapis.com \
  iam.googleapis.com cloudscheduler.googleapis.com logging.googleapis.com \
  aiplatform.googleapis.com secretmanager.googleapis.com
```

**Check:** 11 lines, one per API.

```bash
gcloud services list --enabled --format='value(config.name)' \
  | grep -E 'artifactregistry|cloudbuild|run\.|firestore|pubsub|storage\.|iam\.|cloudscheduler|logging|aiplatform|secretmanager'
```

## 2. Artifact Registry, then build and push the image

**What:** Artifact Registry is a private container registry in the project. **Used for:** the one
LeadPulse image. The API, worker and voice service all run it; the `ROLE` env var decides which
routes it serves. **The repository exists in leadpulse-cu; build a new image whenever `main`
changes.**

```bash
gcloud artifacts repositories create leadpulse --repository-format=docker --location=$REGION
```

`--location` puts the registry next to Cloud Run, so pulls stay in-region.

Build from `main` for `linux/amd64`. Cloud Run does not run arm64 images, which is what a Mac
builds by default. `GIT_SHA` is baked into the image and shown by `/health`, so you can tell which
commit is running.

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

`configure-docker` lets Docker push to the registry with your gcloud login. The services are
deployed with `$IMAGE`, the digest, so a later push to the same tag cannot change what runs.

**Check:** one row with your tag; `echo` printed a path ending in `@sha256:` and 64 hex digits.

```bash
gcloud artifacts docker tags list $REPO --filter="tag~$TAG"
```

## 3. Bucket and lease packets

**What:** a Cloud Storage bucket. **Used for:** the lease packets, one folder per property with
the lease PDF, the rental application and `manifest.json` (where each clause sits: page, section,
text). The worker downloads a property's packet the first time it needs it and builds its search
index from it. **The bucket exists in leadpulse-cu.**

```bash
gcloud storage buckets create gs://$BUCKET --location=$REGION \
  --uniform-bucket-level-access --public-access-prevention
```

- `--uniform-bucket-level-access`: permissions are set on the bucket only, never per object, so
  there is one place to look.
- `--public-access-prevention`: nothing in the bucket can ever be made public, even by mistake.

**Why a content-hash prefix:** the packets are uploaded under `packets/<hash>/`, where the hash is
computed from the files themselves. A rebuilt packet gets a new folder instead of overwriting the
old one, so a running worker never reads a mix of old and new files, and switching versions is a
single env var change (`HANDBOOK_PREFIX`) that you can roll back. This command computes the same
hash Terraform does (SHA-256 over the files' SHA-256s, sorted by path, first 12 characters):

```bash
HANDBOOK_PREFIX=packets/$(cd src/leadpulse/packets && for f in $(ls -d */* | LC_ALL=C sort); do
  shasum -a 256 "$f" | cut -c1-64; done | tr -d '\n' | shasum -a 256 | cut -c1-12)
echo "$HANDBOOK_PREFIX"
gcloud storage cp --recursive src/leadpulse/packets/* gs://$BUCKET/$HANDBOOK_PREFIX/
```

For the packets on `main` today, `echo` prints `packets/19d552edb31f`.

**Check:** nine objects, three per property.

```bash
gcloud storage ls --recursive gs://$BUCKET/$HANDBOOK_PREFIX/
```

```text
gs://…/packets/19d552edb31f/aspen-court/lease.pdf
gs://…/packets/19d552edb31f/aspen-court/manifest.json
gs://…/packets/19d552edb31f/aspen-court/rental-application.pdf
gs://…/packets/19d552edb31f/maple-flats/manifest.json
…
```

Keep `HANDBOOK_PREFIX` set; step 7 passes it to the services.

## 4. Firestore

**What:** a serverless document database. **Used for:** every inquiry, as one document in the
`leadpulse_inquiries` collection holding the input, state, outbox flag, worker lease, results and
delivery records. Keeping all of that in one document means accepting an inquiry and marking it
"to publish" is a single transaction, and a worker's claim is a transaction on the same document.
**Exists in leadpulse-cu.**

```bash
gcloud firestore databases create --database='(default)' --location=$REGION --type=firestore-native
```

- `--database='(default)'`: the client library uses the default database unless told otherwise.
- `--type=firestore-native`: Native mode supports transactions and the ordered queries the console
  uses; Datastore mode is a different API.
- `--location`: permanent. A database cannot be moved after it is created.

**Check:**

```bash
gcloud firestore databases describe --database='(default)' --format='value(type,locationId)'
```

```text
FIRESTORE_NATIVE	us-central1
```

## 5. Service accounts and IAM

**What:** one service account per role. **Used for:** least privilege. The API and worker can
read and write Firestore and read the packets; only the API may publish tasks; and
`leadpulse-trigger` exists purely as the identity that Pub/Sub and Cloud Scheduler present when
they call the private services. Nothing runs as `trigger`; it only holds the invoker role. **The
three accounts and their roles exist in leadpulse-cu.**

```bash
for role in api worker trigger; do
  gcloud iam service-accounts create leadpulse-$role --display-name="LeadPulse $role"
done
```

```bash
for sa in $API_SA $WORKER_SA; do
  gcloud projects add-iam-policy-binding $PROJECT_ID --member=serviceAccount:$sa \
    --role=roles/datastore.user --condition=None
  gcloud storage buckets add-iam-policy-binding gs://$BUCKET --member=serviceAccount:$sa \
    --role=roles/storage.objectViewer
done
```

- `roles/datastore.user` is Firestore read/write. It can only be granted on the whole project.
- `roles/storage.objectViewer` is granted on the bucket, not the project, so these accounts can
  read the packets and nothing else in Cloud Storage.
- `--condition=None` avoids an interactive prompt when the project policy already has conditions.

The API also stores property photos (uploaded on the console's Properties page) in the same
bucket, under `properties/<property>/photos/`. It needs to create and delete objects there, and
only there:

```bash
gcloud storage buckets add-iam-policy-binding gs://$BUCKET --member=serviceAccount:$API_SA \
  --role=roles/storage.objectUser \
  --condition="title=property-photos,expression=resource.name.startsWith(\"projects/_/buckets/$BUCKET/objects/properties/\")"
```

- `roles/storage.objectUser` can read, create, overwrite and delete objects. The condition limits
  it to the `properties/` folder, so the API still cannot change the lease packets.
- Conditions on a bucket need uniform bucket-level access, which step 3 turned on.
- The worker (and `leadpulse-voice`, step 11) only read photos to attach them to replies; the
  `roles/storage.objectViewer` grant above already covers that, so they need nothing new.

The full set of grants, including the ones made in later steps:

| Account | Role | On | Why |
|---|---|---|---|
| api, worker | `roles/datastore.user` | project | read and write inquiries |
| api, worker | `roles/storage.objectViewer` | the bucket | read lease packets and property photos |
| api | `roles/storage.objectUser`, condition `properties/` | the bucket | upload and delete property photos |
| api | `roles/pubsub.publisher` | topic `leadpulse-tasks` | publish new inquiries (step 6) |
| trigger | `roles/run.invoker` | api and worker | Scheduler and Pub/Sub may call them (step 7) |
| Pub/Sub service agent | `roles/iam.serviceAccountTokenCreator` | the trigger account | sign push tokens as trigger (step 8) |
| Pub/Sub service agent | `roles/pubsub.publisher` / `subscriber` | `leadpulse-dead` / `leadpulse-worker` | move failed messages to the dead-letter topic (step 8) |

**Check:** the three accounts, then their project roles.

```bash
gcloud iam service-accounts list --filter='email~^leadpulse-' --format='value(email)'
gcloud projects get-iam-policy $PROJECT_ID --flatten=bindings[].members \
  --filter='bindings.members~leadpulse-' --format='table(bindings.role,bindings.members)'
gcloud storage buckets get-iam-policy gs://$BUCKET
```

Expect `roles/datastore.user` for api and worker in the second command, and
`roles/storage.objectViewer` for both plus the conditional `roles/storage.objectUser` for the API
in the third.

## 6. Pub/Sub topics

**What:** Pub/Sub is a message queue with at-least-once delivery. **Used for:**
`leadpulse-tasks` carries one message per accepted inquiry (just the id; the data stays in
Firestore). `leadpulse-dead` receives messages that failed too many times, and
`leadpulse-inspect` is a plain pull subscription on it so those messages are kept for you to read
instead of disappearing. **Exists in leadpulse-cu.**

```bash
gcloud pubsub topics create leadpulse-tasks
gcloud pubsub topics create leadpulse-dead
gcloud pubsub subscriptions create leadpulse-inspect --topic=leadpulse-dead
gcloud pubsub topics add-iam-policy-binding leadpulse-tasks \
  --member=serviceAccount:$API_SA --role=roles/pubsub.publisher
```

The publisher role is on the topic, so the API can publish to `leadpulse-tasks` and nothing else.

**Check:** both topics, and the API account as publisher.

```bash
gcloud pubsub topics list --format='value(name)'
gcloud pubsub topics get-iam-policy leadpulse-tasks
```

## 7. Cloud Run: api and worker

**What:** Cloud Run runs a container per request and scales instances up and down on its own.
**Used for:** `leadpulse-api` takes inquiries, serves the console and runs the sweep;
`leadpulse-worker` only serves Pub/Sub's push endpoint `/tasks`. **Both exist in leadpulse-cu;
redeploying with these commands replaces their configuration and rolls out `$IMAGE`.**

The env file sets the same variables Terraform sets on every service. `VOICE_MODE` must be `off`
without the voice service, because the code default is `twilio`.

```bash
write_env() {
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
```

`write_env api` writes `/tmp/leadpulse-api.env.yaml` with `ROLE: "api"`; the argument is the role.
`PROFILE=gcp` selects the Firestore and Pub/Sub code paths (locally, `make up` uses the same path
against emulators).

```bash
gcloud run deploy leadpulse-api --image="$IMAGE" --region=$REGION \
  --service-account=$API_SA --no-allow-unauthenticated \
  --cpu=1 --memory=1Gi --timeout=100 --concurrency=20 --min-instances=0 --max-instances=2 \
  --env-vars-file=/tmp/leadpulse-api.env.yaml

gcloud run deploy leadpulse-worker --image="$IMAGE" --region=$REGION \
  --service-account=$WORKER_SA --no-allow-unauthenticated \
  --cpu=1 --memory=1Gi --timeout=100 --concurrency=1 --min-instances=0 --max-instances=$WORKER_LIMIT \
  --env-vars-file=/tmp/leadpulse-worker.env.yaml
```

- `--service-account`: the code runs as the role's own account (step 5), not the default compute
  account, which has Editor on the whole project.
- `--no-allow-unauthenticated`: no `allUsers` invoker. Cloud Run rejects any request without a
  valid identity token for an invoker before it reaches the app. The console has no login of its
  own, so this is what keeps it private.
- `--timeout=100`: the longest a single request may run. An inquiry normally finishes in about a
  second; 100 s leaves room for a cold start plus a slow Gemini call, and stays under the push
  subscription's 110 s ack deadline (step 8).
- `--min-instances=0`: both services scale to zero when idle and cost nothing between requests.
  The price is a cold start of a few seconds on the first request.
- Worker `--concurrency=1`: each worker instance handles one task at a time. Retrieval is
  CPU-bound, so two tasks on one vCPU would just slow each other down, and with one task per
  instance `--max-instances` is exactly the number of inquiries processed in parallel. That is the
  knob the 1/2/4/8 scaling experiments change.
- API `--concurrency=20`: API requests are short and mostly wait on Firestore, so one instance can
  serve many at once.
- `--max-instances`: caps cost and protects Firestore from a burst. Pub/Sub simply waits when the
  workers are all busy.

Allow `trigger` (for Pub/Sub and Scheduler) and you (for the console) to call the services:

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

**Check:** with a token you get the health JSON; without one, 403; and the worker runs the new
digest.

```bash
curl -s -H "Authorization: Bearer $(gcloud auth print-identity-token)" "$API_URL/health"
curl -s -o /dev/null -w '%{http_code}\n' "$API_URL/health"
gcloud run services describe leadpulse-worker --region=$REGION \
  --format='value(spec.template.spec.containers[0].image)'
```

```text
{"status":"ok","version":"0.1.0","git_sha":"<your TAG>"}
403
us-central1-docker.pkg.dev/leadpulse-cu/leadpulse/app@sha256:<your DIGEST>
```

## 8. Push subscription to the worker

**What:** a push subscription makes Pub/Sub deliver each message as an HTTPS POST instead of
waiting for a client to pull it. **Used for:** sending each task to `$WORKER_URL/tasks`. The
worker replies 204 (done, or nothing to do), 503 (another worker holds the lease, so retry later)
or 400 (a malformed message that can never succeed). It needs the worker URL, so it comes after
step 7. **Exists in leadpulse-cu**, along with the service agent's grants.

The worker is private, so each push must carry a token. Pub/Sub's own service agent signs that
token *as* `leadpulse-trigger`, which needs `serviceAccountTokenCreator` on the trigger account.
The agent also needs to publish to the dead-letter topic and acknowledge on the source
subscription so it can move a failed message across.

The agent normally exists already. In a brand-new project, create it first with
`gcloud beta services identity create --service=pubsub.googleapis.com` (needs the `beta`
component: `gcloud components install beta`).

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

- `--push-auth-service-account` and `--push-auth-token-audience`: Cloud Run accepts the push only
  if the token's account is an invoker (`trigger`, step 7) and its audience is the service's URL.
- `--ack-deadline=110`: how long Pub/Sub waits for a response before it assumes the delivery
  failed and sends it again. It is longer than the worker's 100 s timeout, so Pub/Sub never
  redelivers a task that is still running. If it were shorter, a slow task would be delivered a
  second time mid-run and that copy would bounce off the lease with a 503, burning an attempt.
- `--min-retry-delay` / `--max-retry-delay`: exponential backoff between attempts, so a brief
  outage (Firestore hiccup, cold start) is retried quickly and a longer one does not hammer the
  worker.
- `--max-delivery-attempts=10` and `--dead-letter-topic`: after 10 failed deliveries, roughly 10
  to 15 minutes of backoff, the message moves to `leadpulse-dead` instead of retrying forever. The
  worker itself marks an inquiry `FAILED` after 5 claims (`MAX_ATTEMPTS`); the extra Pub/Sub
  attempts cover 503s from a busy lease, which are not claims.

If the subscription already exists and the worker URL changed, update it instead:

```bash
gcloud pubsub subscriptions update leadpulse-worker --push-endpoint="$WORKER_URL/tasks" \
  --push-auth-service-account=$TRIGGER_SA --push-auth-token-audience="$WORKER_URL"
```

**Check:**

```bash
gcloud pubsub subscriptions describe leadpulse-worker \
  --format='yaml(ackDeadlineSeconds,pushConfig,deadLetterPolicy,retryPolicy)'
```

```text
ackDeadlineSeconds: 110
deadLetterPolicy:
  deadLetterTopic: projects/leadpulse-cu/topics/leadpulse-dead
  maxDeliveryAttempts: 10
pushConfig:
  oidcToken:
    audience: https://leadpulse-worker-….run.app
    serviceAccountEmail: leadpulse-trigger@leadpulse-cu.iam.gserviceaccount.com
  pushEndpoint: https://leadpulse-worker-….run.app/tasks
retryPolicy:
  maximumBackoff: 120s
  minimumBackoff: 10s
```

## 9. Scheduler sweep

**What:** Cloud Scheduler is a managed cron that makes HTTP calls. **Used for:** calling
`POST /ops/sweep` on the API once a minute. The sweep finds inquiries whose outbox is still
pending, meaning the API stored them but the publish to Pub/Sub failed or the instance died in
between, and publishes them again. A sweep that finds nothing does nothing. **Exists in
leadpulse-cu.**

```bash
gcloud scheduler jobs create http leadpulse-sweep --location=$REGION \
  --schedule='* * * * *' --uri="$API_URL/ops/sweep" --http-method=POST \
  --oidc-service-account-email=$TRIGGER_SA --oidc-token-audience="$API_URL"
```

- `--schedule='* * * * *'`: cron syntax for every minute, which bounds how long a lost publish can
  sit before it is retried.
- `--oidc-service-account-email` / `--oidc-token-audience`: same idea as the push subscription.
  The API is private, so Scheduler presents a token as `trigger` for the API's URL.

If the job exists but points at an old URL, run `gcloud scheduler jobs update http
leadpulse-sweep` with the same flags.

**Check:** `ENABLED`, the API URL, and a recent attempt. An empty status means the last call
succeeded; a failing job shows a `code` there.

```bash
gcloud scheduler jobs describe leadpulse-sweep --location=$REGION \
  --format='value(state,httpTarget.uri,lastAttemptTime,status)'
```

```text
ENABLED	https://leadpulse-api-….run.app/ops/sweep	2026-…Z
```

## 10. Optional: Gemini extraction

**What:** Vertex AI's Gemini models. **Used for:** reading the inquiry's free text (name, budget,
move-in date, the questions). The default `fake` backend is deterministic and free; the lease
answers come from retrieval either way, and Gemini never writes the cited quote. **This spends
credits.** Without the role the worker logs `PermissionDenied` from `aiplatform`.

```bash
gcloud projects add-iam-policy-binding $PROJECT_ID --member=serviceAccount:$WORKER_SA \
  --role=roles/aiplatform.user --condition=None
gcloud run services update leadpulse-worker --region=$REGION \
  --update-env-vars=LLM_BACKEND=gemini,GEMINI_MODEL=gemini-3.1-flash-lite
```

`--update-env-vars` changes only the named variables and keeps the rest, and rolls out a new
revision.

**Check:** submit an inquiry (smoke test below) and look for the model in the worker log:

```bash
gcloud run services logs read leadpulse-worker --region=$REGION --limit=20
```

To turn it off: `--update-env-vars=LLM_BACKEND=fake`.

The worker also uses the model to tidy the open questions the manager sees (one call per
escalated inquiry, 10 s timeout, rule fallback). The console's two manager helpers, "Re-check
questions" and the property-details suggestion under a typed answer, run on the **API**. With
the API on `LLM_BACKEND=fake` (the default) they use the rules and cost nothing. To let them use
Gemini too (one call per re-check or per paused answer):

```bash
gcloud projects add-iam-policy-binding $PROJECT_ID --member=serviceAccount:$API_SA \
  --role=roles/aiplatform.user --condition=None
gcloud run services update leadpulse-api --region=$REGION \
  --update-env-vars=LLM_BACKEND=gemini,GEMINI_MODEL=gemini-3.1-flash-lite
```

## 11. Optional: voice callbacks over Twilio

**What:** a third Cloud Run service running the same image with `ROLE=voice`. **Used for:** when
an inquiry has a phone number, the worker asks Twilio to call it; Twilio fetches call
instructions from the voice service, streams the audio to it over a WebSocket, and the agent
answers from the lease using Gemini Live. **Uses Gemini Live (credits) and Twilio balance. Not set
up in leadpulse-cu.**

1. **Twilio console:** on a trial account, add your cell under *Phone Numbers → Verified Caller
   IDs*. A trial can only call verified numbers, and each call is capped at 10 minutes.

2. **Variables.** `read -s` reads the token without showing or saving it. `VOICE_BASE_URL` uses
   Cloud Run's deterministic URL (`<service>-<project number>.<region>.run.app`), which is known
   before the service exists, so the worker and the voice service can name each other.
   `VOICE_ALLOWED_NUMBERS` is comma-separated; the agent refuses to call anything else.

   ```bash
   read -s TWILIO_AUTH_TOKEN
   TWILIO_ACCOUNT_SID=ACxxxxxxxxxxxxxxxx
   TWILIO_FROM_NUMBER=+1xxxxxxxxxx
   VOICE_ALLOWED_NUMBERS=+1xxxxxxxxxx
   VOICE_MIN_INSTANCES=0
   VOICE_BASE_URL=https://leadpulse-voice-$PROJECT_NUMBER.$REGION.run.app
   VOICE_MODE=twilio
   ```

3. **Secret.** Secret Manager keeps the token out of env files and revision history; Cloud Run
   injects it at start-up. `--data-file=-` reads from stdin, so the token never lands on disk.

   ```bash
   printf '%s' "$TWILIO_AUTH_TOKEN" | gcloud secrets create twilio-auth-token \
     --replication-policy=automatic --data-file=-
   unset TWILIO_AUTH_TOKEN
   ```

4. **Voice account and roles.** Same Firestore and packet access as the worker, plus publishing
   (a finished call queues the inquiry for its follow-up email) and Vertex AI for Gemini Live. The
   worker also reads the token, because it is the one that asks Twilio to place the call.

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

5. **Voice service.** This one is public (`--allow-unauthenticated`, an `allUsers` invoker)
   because Twilio cannot present a Google identity token. Instead, the app checks the
   `X-Twilio-Signature` header on every webhook: Twilio signs the full URL and parameters with your
   auth token, and anything unsigned or mis-signed gets 403. The media WebSocket uses a one-time
   token handed out in a signed response. The signature covers the URL, which is why
   `VOICE_BASE_URL` must be exactly the URL Twilio calls. `--timeout=900` lets one call hold its
   WebSocket for up to 15 minutes.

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

   `--set-secrets=ENV=secret:version` exposes the secret as an env var.

6. **Point the API and worker at it.** Only the worker and the voice service get the token.
   `--update-env-vars` changes just these variables. Don't use `write_env` here: its file
   replaces every plain variable and would put `LLM_BACKEND`, `GEMINI_MODEL` and
   `DELIVERY_MODE` back to their defaults.

   ```bash
   VOICE_ENV=VOICE_MODE=twilio,VOICE_BASE_URL=$VOICE_BASE_URL,VOICE_ALLOWED_NUMBERS=$VOICE_ALLOWED_NUMBERS,TWILIO_ACCOUNT_SID=$TWILIO_ACCOUNT_SID,TWILIO_FROM_NUMBER=$TWILIO_FROM_NUMBER
   gcloud run services update leadpulse-api --region=$REGION --update-env-vars="$VOICE_ENV"
   gcloud run services update leadpulse-worker --region=$REGION --update-env-vars="$VOICE_ENV" \
     --update-secrets=TWILIO_AUTH_TOKEN=twilio-auth-token:latest
   ```

   If you list more than one allowed number, `--update-env-vars` would split on their commas.
   Write it as `^;^VOICE_MODE=twilio;VOICE_ALLOWED_NUMBERS=+1…,+1…;…` instead: the `^;^`
   prefix makes `;` the separator.

7. **Recording a demo:** with `--min-instances=0` the first webhook of a call can wait several
   seconds for a cold start, which the caller hears as silence. Keep one instance warm while
   recording, and set it back right after, because a warm instance is billed all the time.

   ```bash
   gcloud run services update leadpulse-voice --region=$REGION --min-instances=1
   gcloud run services update leadpulse-voice --region=$REGION --min-instances=0
   ```

**Check:** `/health` answers without a token, and an unsigned webhook gets 403.

```bash
curl -s "$VOICE_BASE_URL/health"
curl -s -o /dev/null -w '%{http_code}\n' -X POST "$VOICE_BASE_URL/voice/status?id=check"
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

## 12. Optional: Gmail intake (push)

**What:** LeadPulse reads a dedicated test inbox (`leadpulse.cu@gmail.com`) and turns each email
into an inquiry. **How it works:** Gmail's `users.watch` publishes a small notification ("the
mailbox changed; historyId is now N", no message content) to a Pub/Sub topic. A push subscription
delivers it to the API's `/gmail/push`, which reads `history.list` from the last position it
stored and creates one inquiry per new email through the same idempotent path as the API
(`gmail:<message id>`), so the worker picks it up within a second or two. A Scheduler job runs
`/ops/gmail-sync` every 5 minutes as a safety net, and another renews the watch daily, because a
watch expires after 7 days. **Not set up in leadpulse-cu.**

Sending is separate: with `DELIVERY_MODE=capture` (the default) the replies are stored on the
inquiry and nothing is sent. Set `DELIVERY_MODE=gmail` only if you want real replies, and then
only to the two addresses in `GMAIL_TEST_RECIPIENT` and `MANAGER_EMAIL`; the code refuses any
other recipient.

1. **OAuth client and consent screen.** In the Cloud console for `leadpulse-cu`:
   *Google Auth Platform → Branding*: app name LeadPulse, your email as support and developer
   contact. *Audience*: User type **External**, publishing status **Testing**, and add
   `leadpulse.cu@gmail.com` under **Test users**. *Data access*: add the scope
   `https://www.googleapis.com/auth/gmail.modify`. *Clients → Create client*: type **Desktop
   app**, then download the JSON.

   Testing mode keeps the app private to the listed test users and needs no Google review. The
   trade-off: Google expires refresh tokens of Testing apps after 7 days, so repeat steps 2 and 3
   weekly (or before a demo).

2. **Authorize once** on your Mac, signed in to the browser as the test inbox. `gmail.modify` is
   the one scope the code needs: read messages and history, `users.watch`, relabel, import and
   send. It cannot permanently delete mail.

   ```bash
   gcloud services enable gmail.googleapis.com
   uv run --with google-auth-oauthlib python scripts/gmail_auth.py ~/Downloads/client_secret_XXXX.json
   ```

   This writes `.leadpulse/authorized.json` (gitignored): the client id and secret plus a refresh
   token, which is what `Credentials.from_authorized_user_file` reads.

3. **Secret, and who may read it.** The API reads the inbox; the worker needs it only to send.

   ```bash
   gcloud secrets create gmail-authorized --replication-policy=automatic \
     --data-file=.leadpulse/authorized.json
   for sa in $API_SA $WORKER_SA; do
     gcloud secrets add-iam-policy-binding gmail-authorized \
       --member=serviceAccount:$sa --role=roles/secretmanager.secretAccessor
   done
   ```

   After re-authorizing (step 2), add a new version instead:
   `gcloud secrets versions add gmail-authorized --data-file=.leadpulse/authorized.json`.
   Running services read `latest` when a new instance starts; force that with any `services update`.

4. **Mount it and point the code at it.** `--update-secrets` with a path mounts the secret as a
   file. `MANAGER_EMAIL` and `GMAIL_TEST_RECIPIENT` are the only addresses Gmail delivery will
   send to.

   ```bash
   for svc in leadpulse-api leadpulse-worker; do
     gcloud run services update $svc --region=$REGION \
       --update-secrets=/secrets/gmail/authorized.json=gmail-authorized:latest \
       --update-env-vars=GMAIL_CREDENTIALS_FILE=/secrets/gmail/authorized.json,MANAGER_EMAIL=$MANAGER_EMAIL,GMAIL_TEST_RECIPIENT=you@example.com
   done
   ```

   For real replies add `,DELIVERY_MODE=gmail` to that variable list; leave it out to keep
   capture mode.

5. **Topic, and Gmail's right to publish.** Gmail publishes as its own service account,
   `gmail-api-push@system.gserviceaccount.com`, so that account needs the publisher role on this
   one topic. Without it `users.watch` fails with a permission error.

   ```bash
   gcloud pubsub topics create leadpulse-gmail-events
   gcloud pubsub topics add-iam-policy-binding leadpulse-gmail-events \
     --member=serviceAccount:gmail-api-push@system.gserviceaccount.com --role=roles/pubsub.publisher
   ```

6. **Push subscription to the API.** Same pattern as the worker's (step 8): an OIDC token as
   `trigger` with the API's URL as audience. 60 s is plenty for one history read; failures go to
   the same dead-letter topic.

   ```bash
   gcloud pubsub subscriptions create leadpulse-gmail-push --topic=leadpulse-gmail-events \
     --ack-deadline=60 \
     --push-endpoint="$API_URL/gmail/push" \
     --push-auth-service-account=$TRIGGER_SA --push-auth-token-audience="$API_URL" \
     --dead-letter-topic=leadpulse-dead --max-delivery-attempts=10 \
     --min-retry-delay=10s --max-retry-delay=120s
   gcloud pubsub subscriptions add-iam-policy-binding leadpulse-gmail-push \
     --member=serviceAccount:$PUBSUB_AGENT --role=roles/pubsub.subscriber
   ```

   The API answers 204 when everything new is stored and 503 on a transient Gmail error, so
   Pub/Sub retries; a burst of notifications is read in one pass.

7. **The two Scheduler jobs.** `gmail-sync` catches anything a missed push left behind; it reads
   from the same position as the push, so the two never create duplicates. `gmail-watch` renews
   the 7-day watch every morning.

   ```bash
   gcloud scheduler jobs create http leadpulse-gmail-sync --location=$REGION \
     --schedule='*/5 * * * *' --uri="$API_URL/ops/gmail-sync" --http-method=POST \
     --oidc-service-account-email=$TRIGGER_SA --oidc-token-audience="$API_URL"
   gcloud scheduler jobs create http leadpulse-gmail-watch --location=$REGION \
     --schedule='0 6 * * *' --uri="$API_URL/ops/gmail-watch" --http-method=POST \
     --oidc-service-account-email=$TRIGGER_SA --oidc-token-audience="$API_URL"
   ```

8. **Start the watch now** instead of waiting for 6:00. The first call also stores the starting
   position, so mail that arrived earlier is left to the label poll.

   ```bash
   gcloud scheduler jobs run leadpulse-gmail-watch --location=$REGION
   ```

**Check:** send an email to the inbox from another account, mentioning a property ("Is parking
included at Maple Flats?"). It appears in the console within a few seconds, and its timeline shows
"Push notification received". Then:

```bash
infra/verify-cloud.sh --with-gmail
```

expects every Gmail line to pass and the Status page's Gmail row to read "Push active, expires …,
last event … ago".

**Which property?** An email is routed by its `LeadPulse/<property>` label if it has one, then a
`+<property>` address (`leadpulse.cu+maple-flats@gmail.com`), then the property's name in the
subject or body. An email that names no property is skipped and logged.

**Load from the inbox.** `scripts/gmail_load.py` imports persona emails into the inbox with
`users.messages.import`: they arrive in INBOX like real mail, keep the persona's From address and
send nothing. Each carries a run id, which keeps it on the free path (deterministic extraction,
emails captured). It prints when each one was picked up and by which path:

```bash
uv run python scripts/gmail_load.py --count 10 --property maple-flats \
  --credentials .leadpulse/authorized.json --api-url "$API_URL"
```

## Turning on optional features

Gemini, Gmail intake and real email are each off until you turn them on, and each is a setting
on the **worker**: the worker extracts, answers and sends, and the API only accepts and
publishes. The Status page reads the worker's settings, which the worker records in Firestore
when it starts (images from 2026-12-03 on). An older worker image records nothing, so the page
falls back to the API's own env and can show Gemini as off while the worker uses it.

See what each service runs with (secret values are never printed; secrets show only their name):

```bash
for svc in leadpulse-api leadpulse-worker; do
  echo "== $svc"
  gcloud run services describe $svc --region=$REGION --format=json \
    | jq -r '.spec.template.spec.containers[0].env[] | select(.name|test("LLM|GEMINI|DELIVERY|GMAIL|MANAGER|SMTP")) | "\(.name)=\(.value // (if .valueFrom then "<secret " + .valueFrom.secretKeyRef.name + ">" else "" end))"'
done
```

On 2026-12-03 leadpulse-cu had `LLM_BACKEND=gemini` and `GEMINI_MODEL=gemini-3.1-flash-lite` on
the worker and `LLM_BACKEND=fake` on the API, `DELIVERY_MODE=capture` on both and no Gmail
credentials. So Gemini was already on; the Status page was wrong about it until the worker began
reporting its settings.

### Gemini on Vertex AI

What it needs: the Vertex AI API, `roles/aiplatform.user` for the worker's service account, and
two env vars. The code calls the model on the `global` endpoint with the project from
`GOOGLE_CLOUD_PROJECT`, so no key or secret is involved. It spends credits: about $0.41 per
1,000 inquiries in tokens ([cost](../docs/evidence/cost.md)).

```bash
gcloud services enable aiplatform.googleapis.com
gcloud projects add-iam-policy-binding $PROJECT_ID --member=serviceAccount:$WORKER_SA \
  --role=roles/aiplatform.user --condition=None
gcloud run services update leadpulse-worker --region=$REGION \
  --update-env-vars=LLM_BACKEND=gemini,GEMINI_MODEL=gemini-3.1-flash-lite
gcloud run services update leadpulse-api --region=$REGION \
  --update-env-vars=LLM_BACKEND=gemini,GEMINI_MODEL=gemini-3.1-flash-lite
```

The API does not call Gemini for emailed or posted inquiries; setting it there too keeps
`/api/config` and the console's model label consistent with the worker. The first three commands
are already done in leadpulse-cu (step 1, step 10). **Check:** the Status page shows
"gemini-3.1-flash-lite on the worker". To turn it off, set `LLM_BACKEND=fake` on both. Load tests
never call Gemini either way.

### Gmail intake

Follow [step 12](#12-optional-gmail-intake-push). In short:

1. Create an OAuth client (Desktop app) in the consent screen's Testing mode with
   `leadpulse.cu@gmail.com` as a test user and the `gmail.modify` scope.
2. Run `scripts/gmail_auth.py` once to get `.leadpulse/authorized.json` (a refresh token).
   In Testing mode it expires after 7 days; rerun and add a new secret version.
3. Store it as the secret `gmail-authorized` and let both service accounts read it.
4. Mount it at `/secrets/gmail/authorized.json` on the API and worker with
   `GMAIL_CREDENTIALS_FILE` pointing at it.
5. Create the topic `leadpulse-gmail-events`, let `gmail-api-push@system.gserviceaccount.com`
   publish to it, and create the push subscription to `/gmail/push`.
6. Create the Scheduler jobs `leadpulse-gmail-sync` (every 5 minutes) and
   `leadpulse-gmail-watch` (daily), then run the watch job once.

**Check:** `infra/verify-cloud.sh --with-gmail`, and the Status page's Gmail intake row reads
"Push active, expires …".

### Real email delivery

The code supports three `DELIVERY_MODE`s:

| Mode | What it does | Needs |
|---|---|---|
| `capture` (default) | Builds both emails and stores them on the inquiry; sends nothing | nothing |
| `gmail` | Sends through the Gmail API (`users.messages.send`) as `leadpulse.cu@gmail.com`, and only to `MANAGER_EMAIL` and `GMAIL_TEST_RECIPIENT`. Any other recipient fails the delivery, on purpose, so a test deployment cannot email strangers | the same `authorized.json` as Gmail intake, mounted on the worker |
| `smtp` | Plain SMTP to `SMTP_HOST:SMTP_PORT` without login or TLS | a relay that accepts that, such as Mailpit locally; not Gmail's SMTP, which needs both |

For the cloud, use `gmail`. The `gmail.modify` scope that `scripts/gmail_auth.py` requests already
covers sending, so no extra scope or new token is needed. If you have done Gmail intake, the
secret and service-account access already exist:

```bash
gcloud run services update leadpulse-worker --region=$REGION \
  --update-secrets=/secrets/gmail/authorized.json=gmail-authorized:latest \
  --update-env-vars=DELIVERY_MODE=gmail,GMAIL_CREDENTIALS_FILE=/secrets/gmail/authorized.json,MANAGER_EMAIL=$MANAGER_EMAIL,GMAIL_TEST_RECIPIENT=you@example.com
```

Without Gmail intake, first do steps 1 to 3 of step 12 (OAuth client, `gmail_auth.py`, secret
and `roles/secretmanager.secretAccessor` for `$WORKER_SA`). **Check:** the Status page's Email
delivery row reads "Gmail API, to the manager and the test recipient only". Then send one inquiry
with `reply_to` set to `GMAIL_TEST_RECIPIENT`, and look for both emails in Gmail's Sent folder.
`verify-cloud.sh` skips its smoke inquiry when delivery is not `capture`; pass `--with-email` to
let it send its two emails. To turn sending off: `--update-env-vars=DELIVERY_MODE=capture`.

**Follow-ups from the console are sent by the API, not the worker.** When the manager answers an
open question and chooses **Send follow-up**, the API builds and sends that email with its own
`DELIVERY_MODE`. With the API on `capture` (the default) the follow-up is stored on the inquiry
and shown as captured. To send follow-ups through Gmail as well, give the API the same secret and
variables (its service account needs `roles/secretmanager.secretAccessor` on `gmail-authorized`;
it already has it if the API does Gmail intake):

```bash
gcloud run services update leadpulse-api --region=$REGION \
  --update-secrets=/secrets/gmail/authorized.json=gmail-authorized:latest \
  --update-env-vars=DELIVERY_MODE=gmail,GMAIL_CREDENTIALS_FILE=/secrets/gmail/authorized.json,MANAGER_EMAIL=$MANAGER_EMAIL,GMAIL_TEST_RECIPIENT=you@example.com
```

### Live phone call (Twilio)

**How a call happens:**

1. In the console, **New inquiry** has a **Phone (optional)** field. It appears when the API has
   `VOICE_MODE=twilio` and a `VOICE_BASE_URL`, or locally with `make voice-up`. A US number written in the message also counts. The API stores
   the number in E.164 form (`+13035550123`).
2. The worker picks up the inquiry. If the number is in `VOICE_ALLOWED_NUMBERS`, the worker
   asks Twilio to call it before sending any email. The inquiry shows **Calling**, and the
   detail pane gets a **Phone call** section.
3. Twilio fetches `/voice/answer` from `leadpulse-voice`. A signed request gets back a
   `<Connect><Stream>` pointing at `/voice/stream` with a one-time token. The voice service then
   bridges the call's audio to Gemini Live. The agent answers from the handbook
   (`search_handbook`), and flags rent, discounts and anything unanswered for the manager.
4. When the call ends, Twilio posts `/voice/status`. The inquiry goes back through the outbox,
   and the worker sends the recap and the manager summary (captured unless real delivery is
   on). The transcript shows in the **Phone call** section.

Unanswered, busy, failed and not-allowed calls fall back to the normal email reply. The worker
dials an inquiry at most once.

**State of leadpulse-cu on 2026-12-03:** the `TWILIO_ACCOUNT_SID` and `TWILIO_FROM_NUMBER`
variables exist on the API and worker, but the Twilio account itself owns no phone number and has
no verified caller ID yet, so no call can be placed. Before anything else, claim the trial number
in the Twilio console (it becomes `TWILIO_FROM_NUMBER`; update the variable if it differs) and
verify the phone you will answer on. `VOICE_MODE=off`, and `VOICE_BASE_URL` and
`VOICE_ALLOWED_NUMBERS` are empty. There is no `twilio-auth-token` secret, no `leadpulse-voice`
service account and no `leadpulse-voice` service. The image must be from 2026-12-03 or later for
the console's phone field.

**In the Twilio console, once:**

- *Phone Numbers → Manage → Buy a number* (on a trial, "Get your first Twilio phone number"
  on the account dashboard): claim one US number with voice. A trial account gets one for free.
  This is the `TWILIO_FROM_NUMBER`, in E.164 form.
- *Phone Numbers → Manage → Verified Caller IDs:* add the phone you will answer on and confirm
  the code. A trial account can only call verified numbers.
- The Twilio number needs no voice webhook. The worker passes the answer and status URLs with
  each call, so leave the number's "A call comes in" setting alone.
- *Voice → Settings → Geo permissions:* the United States is allowed by default. Calls to
  other countries need their box ticked.
- On a trial account, the call starts with a short notice that it comes from a Twilio trial
  account, and you have to press a key before the agent connects. Each call is capped at
  10 minutes; the agent wraps up at 9.

**In Google Cloud, once.** Run steps 2 to 6 of [step 11](#11-optional-voice-callbacks-over-twilio)
from the repository root, with the Prerequisites variables set. They create the secret, the
`leadpulse-voice` account and roles, and the service, then point the API and worker at it. For
step 2, the SID and number can be read from the worker instead of typed. `write_env voice`
(step 11.5) also writes `HANDBOOK_PREFIX`, `LLM_BACKEND`, `GEMINI_MODEL` and `MANAGER_EMAIL`, so
read those from the worker too; otherwise the voice service starts with an empty prefix (no
documents to answer from) and the fake backend. Set `IMAGE` to what the API runs now:

```bash
read -s TWILIO_AUTH_TOKEN
worker_env() { gcloud run services describe leadpulse-worker --region=$REGION --format=json | jq -r --arg k "$1" '.spec.template.spec.containers[0].env[] | select(.name == $k) | .value'; }
TWILIO_ACCOUNT_SID=$(worker_env TWILIO_ACCOUNT_SID)
TWILIO_FROM_NUMBER=$(worker_env TWILIO_FROM_NUMBER)  # the number claimed above, if this is empty
HANDBOOK_PREFIX=$(worker_env HANDBOOK_PREFIX)
LLM_BACKEND=$(worker_env LLM_BACKEND)
GEMINI_MODEL=$(worker_env GEMINI_MODEL)
MANAGER_EMAIL=$(worker_env MANAGER_EMAIL)
VOICE_ALLOWED_NUMBERS=+1xxxxxxxxxx
VOICE_BASE_URL=https://leadpulse-voice-$PROJECT_NUMBER.$REGION.run.app
VOICE_MODE=twilio
VOICE_MIN_INSTANCES=0
IMAGE=$(gcloud run services describe leadpulse-api --region=$REGION --format='value(spec.template.spec.containers[0].image)')
```

Service settings and the reasons for them (step 11.5):

- **Public ingress:** `--allow-unauthenticated`, because Twilio cannot send a Google identity
  token. Every webhook is checked against `X-Twilio-Signature` instead, and the stream needs the
  one-time token.
- **WebSocket:** Cloud Run supports WebSockets on the normal URL, with nothing to turn on. One
  call is one WebSocket and stays on one instance for its whole life. The stream token is kept
  in Firestore, so `/voice/answer` and `/voice/stream` may land on different instances.
  Session affinity is not needed.
- **Timeout and size:** `--timeout=900` keeps the stream open past Twilio's 10-minute trial cap.
  `--concurrency=20 --max-instances=2` is plenty for a demo. CPU is allocated for the whole
  call, because the open WebSocket counts as an active request.

**Before the demo (about 10 minutes ahead):**

1. `infra/verify-cloud.sh --with-voice`. Every voice line should PASS: the service is Ready and
   public, `VOICE_BASE_URL` is its URL, an unsigned webhook gets 403, voice and worker read the
   same `HANDBOOK_PREFIX`, and the worker has the Twilio variables and token.
2. Keep one voice instance warm, so the first webhook does not wait on a cold start, which the
   caller hears as silence:
   `gcloud run services update leadpulse-voice --region=$REGION --min-instances=1`
3. Check that the Status page shows **Voice agent** as operational.
4. Make a test call. Open the console, choose **New inquiry**, enter your verified number under
   Phone, and use the cat-and-rent sample. Answer, press a key at the trial notice, then ask
   about pets and for a rent discount. After you hang up, the inquiry should show the transcript,
   a recap and a manager summary that flags the discount.

**Cost:**

- **Twilio:** the trial balance pays for calls, at about 1 to 2 cents a minute to a US number.
  A trial number costs nothing extra while the trial lasts.
- **Gemini Live:** Gemini 2.5 Flash Live is billed per token. Audio input is $3 and audio
  output $12 per million tokens, at Cloud Billing catalog list prices on 2026-12-03. Audio is
  about 25 tokens a second, so a minute of conversation is a few cents. The model also re-reads
  the session context on each turn, so a 3-minute call costs on the order of $0.10.
- **Warm voice instance:** 1 vCPU and 1 GiB cost about $0.07 an hour at most while
  `--min-instances=1`.
- Load tests never place calls.

**Afterwards, turn it off.** With `VOICE_MODE=off` the worker never dials and the console hides
the phone field. The service can stay, scaled to zero, at no cost:

```bash
gcloud run services update leadpulse-voice --region=$REGION --min-instances=0
gcloud run services update leadpulse-worker --region=$REGION --update-env-vars=VOICE_MODE=off
gcloud run services update leadpulse-api --region=$REGION --update-env-vars=VOICE_MODE=off
```

To remove it entirely, also run `gcloud run services delete leadpulse-voice --region=$REGION`.
That leaves the `twilio-auth-token` secret, which is free while unused. Delete it with
`gcloud secrets delete twilio-auth-token`.

## Open the console against the cloud

The console is served by the private API, so open it through a local proxy that adds your
identity token to every request:

```bash
gcloud run services proxy leadpulse-api --region=$REGION --port=8011
```

Then open http://localhost:8011. If gcloud says `cloud-run-proxy binary not installed`, install
the component once with `gcloud components install cloud-run-proxy` (or, for a Homebrew gcloud
where that is disabled, download `cloud-run-proxy` from its GitHub releases into your PATH). Port
8011 leaves 8010 free for `make up`.

What you will see:

- **Inbox:** the inquiries in Firestore, newest first. **Hide load test** filters out load runs.
- **Status:** the services this deployment actually has: API, worker, Firestore, Pub/Sub, Cloud
  Storage and Cloud Scheduler, each with its latest result and time, plus Gemini and email
  delivery when the **worker** uses them (the worker records its settings in Firestore at
  startup, since the API's own env may differ). Services you have not turned on are named once
  in a "Not enabled" line at the bottom. Checks run only while the page is open, at most every
  10 seconds, inside the page's own request, so they are timed while the API has CPU. A new
  instance shows "Warming up" for its first minute, a service turns slow or down only after two
  bad checks in a row, and each service has its own slow threshold (500 ms for Firestore and
  Pub/Sub, 800 ms for Cloud Storage, 1 s for the scheduler and worker checks).
- **Load test:** sends 10, 50, 100 or 200 inquiries from your browser (8 at a time, each with
  its own `Idempotency-Key`) or, with Gmail set up, imports them into the inbox and lets the push
  pick them up. Every inquiry carries the run id, and the worker always handles a load inquiry
  with the deterministic extractor and captured email, so a run costs no Gemini calls and sends
  no mail. The page polls `GET /api/load/<run>` every 1.5 seconds and shows completed, in flight,
  failed, throughput, end-to-end p50/p95/p99, a latency-over-time line, the p50/p95 of each stage
  (accept → queued, queue wait, processing, delivery, and email → push for Gmail runs) and each
  service's latest check time. A run of 200 creates 200 Firestore documents and 200 worker
  requests; at Cloud Run and Firestore list prices that is well under a cent.
- **Documents:** the three lease packets, read from the bucket under `HANDBOOK_PREFIX`.

## Updating to a new image

After changes on `main`, build and push as in step 2, then roll both services onto the new
digest. Their env, secrets and IAM stay as they are:

```bash
gcloud run services update leadpulse-api --region=$REGION --image="$IMAGE"
gcloud run services update leadpulse-worker --region=$REGION --image="$IMAGE"
```

Add `leadpulse-voice` if it exists. An update keeps each service's scaling as it is: a service
paused with `--scaling=0` stays paused on the new image and answers "Service Unavailable" (see
Troubleshooting). `infra/verify-cloud.sh` then reports
"running image is the one built from HEAD".

Property details (the Properties page) need no new env vars or secrets: the details live in
Firestore next to the inquiries, and photos go to `$BUCKET` under `properties/`. They do need the
API's conditional `roles/storage.objectUser` grant from step 5; without it, saving details works
but uploading a photo fails with a 500 and a `403` in the API log. Update **api, worker and
voice** together: an older worker does not read the details, and an older voice service does not
use them on calls.

The load test page needs no new env vars, secrets or IAM: it uses the same `/api/inquiries`
route, and `GET /api/load/<run>` reads Firestore with one equality filter on `input.load_run`,
which Firestore's automatic single-field index serves. Update **both** services: an old worker
does not know the load tag and would run load inquiries through Gemini. Gmail as a load source
appears only after step 12. Choosing a worker count in the console needs three IAM grants (see
[Comparing worker counts](#comparing-worker-counts-1-2-4-8)). Without them runs still work and
record "Workers unknown". `WORKER_SERVICE` (default `leadpulse-worker`) and `REGION` (default
`us-central1`) name the service to read, and need setting only if yours differ.

## Comparing worker counts (1, 2, 4, 8)

[`scripts/worker_sweep.sh`](../scripts/worker_sweep.sh) runs one tagged load run per worker count
and labels each "N workers". The console's Load test page, under **Compare runs**, then shows them
side by side: throughput, end-to-end p50/p95/p99 and queue wait. Every run records the setup it
ran against: platform, min and max instances, and concurrency. It needs the new image on both
services (see above), plus `gcloud`, `jq` and `uv` on your machine:

```bash
PROJECT=$PROJECT REGION=$REGION scripts/worker_sweep.sh --size 200            # 1 2 4 8
PROJECT=$PROJECT REGION=$REGION scripts/worker_sweep.sh --size 200 --workers "1 4"
```

For each N it sets `leadpulse-worker` to `--min-instances=N --max-instances=N`, so cold starts
stay out of the numbers. It waits 20 seconds, sends 200 inquiries through the API with your
identity token, and waits until they finish. When the script ends, it puts back the worker's
original min and max. That also happens on Ctrl-C or an error, because the restore runs from an
`EXIT` trap. Each update rolls out a new worker revision, so the sweep leaves four or five
revisions behind; traffic stays on the latest one.

Cost: min instances bill while set, whether busy or not. Eight instances of 1 vCPU and 1 GiB cost
about $0.01 a minute at list prices, so a full sweep of 1+2+4+8 costs a few cents. Load inquiries
use the deterministic extractor and captured email, so there are no Gemini calls and no mail.
If the script is killed with `kill -9` or the laptop sleeps, the trap cannot run. Check and put
the values back by hand:

```bash
gcloud run services describe leadpulse-worker --region=$REGION \
  --format='value(spec.template.metadata.annotations)' | tr ';' '\n' | grep -i scale
gcloud run services update leadpulse-worker --region=$REGION --min-instances=0 --max-instances=2
```

Locally, `make worker-sweep` does the same with `docker compose --scale worker=N` behind the
nginx `workers` proxy. See [`docs/evidence/local-load.md`](../docs/evidence/local-load.md) for
the numbers.

### From the console: worker count and Sweep 1 · 2 · 4 · 8

The Load test page's **New run** form has a **Workers** choice: *As deployed*, 1, 2, 4 or 8.
**Sweep 1 · 2 · 4 · 8** runs one batch on each count in turn.

- With a count chosen, the API pins `leadpulse-worker` to min = max = N through the Cloud Run
  Admin API. It waits for the new revision, the browser sends the run, and then the API puts
  the original min and max back. That also happens when a run fails.
- If the tab is closed halfway, `/ops/sweep` (Cloud Scheduler, every minute) restores any pin
  older than 15 minutes, so min instances never stay billed by accident.
- *As deployed* changes nothing.
- Every run records the worker setup it ran against: platform, min, max and concurrency. The
  API reads these from the worker service when a run starts, so Compare runs labels each run
  "2 workers · N=100 · API · 12:20 AM". An autoscaling tier reads as "up to 2 workers".

**IAM it needs.** Grant three roles to the API's service account. Each is scoped to one
resource, never the whole project:

```bash
gcloud run services add-iam-policy-binding leadpulse-worker --region=$REGION \
  --member=serviceAccount:$API_SA --role=roles/run.developer
gcloud iam service-accounts add-iam-policy-binding $WORKER_SA \
  --member=serviceAccount:$API_SA --role=roles/iam.serviceAccountUser
gcloud artifacts repositories add-iam-policy-binding leadpulse --location=$REGION \
  --member=serviceAccount:$API_SA --role=roles/artifactregistry.reader
```

- `run.developer` on that one service lets the API read and update it.
- `iam.serviceAccountUser` on the worker's account is needed because a new revision runs as
  that account.
- `artifactregistry.reader` on the `leadpulse` repository is needed because Cloud Run checks
  that whoever updates a service can pull its image. This holds even when only the scaling
  changes. Without it the update fails with "Permission
  'artifactregistry.repositories.downloadArtifacts' denied".
- To record the worker count without allowing changes, grant only `roles/run.viewer` on
  `leadpulse-worker` instead.
- Without the grants, runs record "Workers unknown". Choosing a count shows the reason Cloud Run
  gave, which names the missing permission, and the role that grants it. The same reason is in
  the API's logs ("cloud run admin api refused").

What this exposes: anyone who can call the API could redeploy the worker, change its
env or image, or keep its min instances billed until the next sweep. The API is private, though.
Only IAM-authorized callers (the operator, the scheduler) reach it, so that set of people is
the same one that can already run the sweep script. To take the power away again:

```bash
gcloud run services remove-iam-policy-binding leadpulse-worker --region=$REGION \
  --member=serviceAccount:$API_SA --role=roles/run.developer
gcloud iam service-accounts remove-iam-policy-binding $WORKER_SA \
  --member=serviceAccount:$API_SA --role=roles/iam.serviceAccountUser
gcloud artifacts repositories remove-iam-policy-binding leadpulse --location=$REGION \
  --member=serviceAccount:$API_SA --role=roles/artifactregistry.reader
```

**Locally**, the console uses the dev-only `scaler` sidecar in `docker-compose.yaml`
(`scripts/local_scaler.py`). It adds and removes `worker` replicas through the Docker socket,
the way `docker compose --scale` does, and `docker compose ps` lists them as normal replicas.
It mounts the Docker socket, so it stays on the compose network with no published port, and it
exists only in the local stack.

## 13. Verify everything

[`verify-cloud.sh`](verify-cloud.sh) checks every step above in about 30 seconds and prints one
PASS, WARN or FAIL line per check, with the fix for each failure. It only reads, apart from one
smoke inquiry.

```bash
infra/verify-cloud.sh
```

It covers: your login and the project number; the 11 APIs; both services Ready, serving their
latest revision, private (403 without a token), with the right env and the same image digest (and
whether that digest was built from your checkout's HEAD); every service account and IAM grant
from step 5; the nine packet files under `HANDBOOK_PREFIX`; Firestore Native mode; the push
subscription's endpoint, OIDC account, audience, ack deadline and dead-letter policy; the sweep
job's target and last result; `/health` and `/api/status` through your identity token; the
dead-letter backlog; an end-to-end smoke inquiry; and a five-inquiry load run (tagged, so it
uses the deterministic extractor and captured email even when the worker is set up for Gemini)
that checks `/api/load/<run>` reports 5/5 completed and that the inbox hides it by default.

The smoke inquiry posts the Aspen Court cat-and-rent question with a fresh `Idempotency-Key`,
waits for `ESCALATED`, checks the citation (Aspen Court Residential Lease, p. 3, §14) and that
the rent question went to the manager, prints how long each stage took, then posts the same key
again and checks it returns the same inquiry without new work. It is skipped automatically when
it would cost money or send mail:

| Option | Effect |
|---|---|
| `--with-gemini` | run the smoke inquiry even though the worker uses Gemini (one extraction call) |
| `--with-email` | run it even though `DELIVERY_MODE` is not `capture` (sends two real emails) |
| `--with-gmail` | also check Gmail push: the topic and Gmail's publisher grant, the push subscription, the secret mount, the sync and watch jobs, the watch expiry and the last push; runs one `/ops/gmail-sync`, which only reads |
| `--with-voice` | also check the voice service, its `allUsers` invoker, `VOICE_BASE_URL`, the Twilio secret and the worker's Twilio settings; never places a call |
| `--no-smoke` | skip the smoke inquiry and the load run |

`PROJECT`, `REGION` and `PROJECT_NUMBER` default to the course project and can be overridden from
the environment. The script exits 1 if any check failed; warnings do not fail it.

## Smoke test by hand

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

**Logs and dead letters** (`leadpulse-inspect` is normally empty):

```bash
gcloud run services logs read leadpulse-api --region=$REGION --limit=20
gcloud run services logs read leadpulse-worker --region=$REGION --limit=20
gcloud pubsub subscriptions pull leadpulse-inspect --limit=5 --auto-ack
```

**Console:** `gcloud run services proxy leadpulse-api --region=$REGION --port=8011`, then open
http://127.0.0.1:8011.

## Costs and turning things off

Cloud Run scales the api and worker to zero, so an idle deployment costs little. What still costs:

- The sweep calls the API every minute, which wakes an instance and reads Firestore.
- Images in Artifact Registry and objects in the bucket are billed for storage.
- `leadpulse-voice` with `--min-instances=1` is billed for the whole time it is set.
- Gemini and Gemini Live are billed per request; Twilio bills each call.

To pause without deleting, stop the sweep and set manual scaling to zero. Every request then
gets "503 Service is disabled", including Pub/Sub pushes, which retry and then dead-letter, so
pause only when no inquiries are coming in. Undo it with `--scaling=auto` **before** the next
rollout or demo; a new image does not undo it:

```bash
gcloud scheduler jobs pause leadpulse-sweep --location=$REGION
gcloud run services update leadpulse-api --region=$REGION --scaling=0
gcloud run services update leadpulse-worker --region=$REGION --scaling=0
# resume:
gcloud run services update leadpulse-api --region=$REGION --scaling=auto
gcloud run services update leadpulse-worker --region=$REGION --scaling=auto
gcloud scheduler jobs resume leadpulse-sweep --location=$REGION
```

Scale-to-zero already makes an idle deployment cheap, so this pause is rarely needed.

Pause, scale down and remove (`gcloud scheduler jobs resume` undoes the pause):

```bash
gcloud scheduler jobs pause leadpulse-sweep --location=$REGION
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
| Every request (console proxy, `/health`, Pub/Sub push) gets **"Error: Service Unavailable"** / **"Service is disabled"** (503) | The service uses manual scaling with 0 instances (`--scaling=0`, Cloud Run's pause). A new image keeps that setting. Fix: `gcloud run services update leadpulse-api --region=$REGION --scaling=auto`, the same for `leadpulse-worker` (and `leadpulse-voice`), then `gcloud scheduler jobs resume leadpulse-sweep --location=$REGION` if the sweep was paused too. `verify-cloud.sh` flags it. |
| Scheduler job fails with 401 or 403 | Same as above for `leadpulse-api`: OIDC account, audience `$API_URL`, invoker role. |
| Worker log: packet or `manifest.json` **not found** | `HANDBOOK_PREFIX` on the service does not match the folder in the bucket. Compare `gcloud storage ls gs://$BUCKET/packets/` with the env var, and redeploy with the right value. Also check `storage.objectViewer` on the bucket. |
| Worker log: **Permission denied** on `aiplatform` / Vertex AI | The worker (or voice) account lacks `roles/aiplatform.user`, or the API is off. Grant the role; it can take a minute to apply. |
| `curl` to the API returns 403 | You are not in `OPERATOR`, or the token is missing. Use `gcloud auth print-identity-token`. |
| Twilio webhooks get 403 | `VOICE_BASE_URL` differs from the URL Twilio called (scheme, host or a trailing slash). |
| `--allow-unauthenticated` is refused | An organization policy blocks `allUsers`. The voice service cannot work in that project. |
| `gcloud run deploy` fails with an exec format error | The image was built for arm64. Rebuild with `--platform linux/amd64`. |
| A pasted command fails with `command not found: #` | Interactive zsh does not treat `#` as a comment. Run `setopt interactivecomments` or drop the comment. |
