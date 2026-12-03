# Deploy LeadPulse to Google Cloud

The configuration targets project `leadpulse-cu` in `us-central1`. Both Terraform roots check the
project number (`expected_project_number`) before changing anything; override `project_id` and
`expected_project_number` to deploy into a different project.

To build the same deployment without Terraform, use the [gcloud setup guide](manual-setup.md).

## 1. Authenticate

```bash
gcloud auth login
gcloud auth application-default login
gcloud config set project leadpulse-cu
```

The project must have billing enabled. These commands start at the repository root and use
one shell session. Terraform manages resources inside the existing project. If a default Firestore
database already exists, import it into the application state before the first apply.
For an existing deployment, use its foundation state and GCS backend before planning changes.

## 2. Foundation (APIs, state bucket, Artifact Registry)

```bash
cd infra/foundation
terraform init
terraform apply
terraform output
```

This enables the required APIs and creates a versioned bucket for Terraform state and the
`leadpulse` Docker repository. Its own state is stored locally in
`infra/foundation/terraform.tfstate` (gitignored); keep that file.

Record the outputs:

```bash
STATE_BUCKET=$(terraform output -raw state_bucket)
REPO=$(terraform output -raw image_repository)   # us-central1-docker.pkg.dev/leadpulse-cu/leadpulse/app
cd ../..
```

## 3. Build and push the image

The same image runs the API, worker and optional voice service (`ROLE` is set per service). Build for
`linux/amd64`, which Cloud Run requires:

```bash
gcloud auth configure-docker us-central1-docker.pkg.dev
TAG=$(git rev-parse --short HEAD)
docker build --platform linux/amd64 --build-arg GIT_SHA=$TAG -t "$REPO:$TAG" .
docker push "$REPO:$TAG"
DIGEST=$(gcloud artifacts docker images describe "$REPO:$TAG" --format='value(image_summary.digest)')
IMAGE="$REPO@$DIGEST"
```

The application Terraform only accepts an immutable digest (`...@sha256:<64 hex>`).

## 4. Application (Firestore, Pub/Sub, Cloud Run, Scheduler)

```bash
cd infra/application
terraform init -backend-config="bucket=$STATE_BUCKET" -backend-config="prefix=application"
terraform apply -var "image=$IMAGE" -var "operator_member=user:YOUR_EMAIL"
```

| Variable | Default | Description |
|---|---|---|
| `image` | *(required)* | Artifact Registry image digest |
| `operator_member` | *(required)* | IAM member allowed to invoke the private API, e.g. `user:you@colorado.edu` |
| `worker_limit` | `2` | Maximum worker instances: 1, 2, 4 or 8 |
| `gemini_model` | `""` | Set to a Vertex AI model ID to enable Gemini extraction |
| `gmail_secret` | `""` | Existing Secret Manager secret with Gmail OAuth JSON; enables Gmail delivery and `/ops/gmail-sync` |
| `manager_email` / `gmail_test_recipient` | `manager@example.test` / `""` | Test mailboxes; both must be set when `gmail_secret` is set |
| `project_id`, `expected_project_number`, `region` | `leadpulse-cu`, `825143605547`, `us-central1` | Target project |

This creates the Firestore database, a bucket with every property packet under a content-hashed
prefix, the `leadpulse-tasks` topic with an OIDC-authenticated push subscription to the worker and
a dead-letter topic, one service account per role, the `leadpulse-api` and `leadpulse-worker`
Cloud Run services (both private), and a Cloud Scheduler job that calls `/ops/sweep` every minute.
Without `gmail_secret`, deliveries run in `capture` mode and are recorded on the inquiry instead
of being emailed.

## 5. Use the deployed service

Both services are private (no `allUsers` invoker); an unauthenticated request gets HTTP 403. The operator and the scheduled-job service account have invoker access.

**Option A: identity token (works everywhere).**

```bash
API=$(cd infra/application && terraform output -raw api_url)
TOKEN=$(gcloud auth print-identity-token)
curl -H "Authorization: Bearer $TOKEN" "$API/health"
curl -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -X POST "$API/api/inquiries" \
  -d '{"property_id":"aspen-court","source_id":"cloud-demo-1","message":"Can I bring my indoor cat? Would the owner consider a lower rent?"}'
curl -H "Authorization: Bearer $TOKEN" "$API/api/inquiries/<id from the response>"
```

The inquiry moves `RECEIVED` → `PROCESSING` → `ESCALATED` within a few seconds. Posting the same
`source_id` again returns the same inquiry; posting it with a different message returns 409.

**Option B: local proxy (console and CLI).** This needs the `cloud-run-proxy` gcloud component; if
the command fails with "cloud-run-proxy binary not installed", run
`gcloud components install cloud-run-proxy` or use option A. Port 8011 avoids clashing with
`make up` on 8010:

```bash
gcloud run services proxy leadpulse-api --region us-central1 --port 8011
```

Then open http://127.0.0.1:8011, or in another terminal:

```bash
uv run leadpulse --url http://127.0.0.1:8011 submit --key cloud-demo-2 --wait
```

Logs: `gcloud run services logs read leadpulse-worker --region us-central1`.

**What the default deployment does not include:**

- **Email:** with no `gmail_secret`, delivery runs in `capture` mode. Both emails are built and
  stored on the inquiry (`deliveries`) but nothing is sent.
- **Redis:** Terraform creates no Redis, so the cloud uses `CACHE_MODE=memory` (index and results
  cached per Cloud Run instance).
- **Gemini:** off unless `-var gemini_model=<model id>` is passed (for example
  `gemini-3.1-flash-lite`); that also grants the worker `roles/aiplatform.user`.

**Idle costs.** The scheduled sweep still invokes the API once a minute. Check Cloud Billing for
actual charges from those requests, Firestore reads, container images and document storage.
The [recorded cloud run](../docs/evidence/cloud-run.md) identifies the revision used in the demo.

To turn on Talk to an agent (Gemini Live in the console), see [Talk to an agent](../docs/talk-to-an-agent.md).

## 6. Tear down

```bash
cd infra/application && terraform destroy -var "image=$IMAGE" -var "operator_member=user:YOUR_EMAIL"
```

The Firestore database uses `deletion_policy = "ABANDON"`, so it stays in the project after
destroy. The foundation state bucket has `prevent_destroy` set.
