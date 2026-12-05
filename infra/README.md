# Deploying LeadPulse to Google Cloud

Terraform provisions the Google Cloud stack in two stages:

1. `infra/foundation` — enables required GCP APIs and creates the Terraform state bucket and Artifact Registry repository.
2. `infra/application` — deploys Firestore, lease packets in Cloud Storage, Pub/Sub (with dead-letter topic), the private `leadpulse-api` and `leadpulse-worker` Cloud Run services, and Cloud Scheduler jobs.

`make cloud-up` runs both stages and builds and pushes the `linux/amd64` container image in between.

## Prerequisites

- Git, Docker Desktop (running), and [uv](https://docs.astral.sh/uv/getting-started/installation/)
- [Google Cloud CLI](https://cloud.google.com/sdk/docs/install) (`gcloud`)
- Terraform 1.6 or later (`brew install terraform`)
- A Google Cloud project with billing enabled

## Deploy and verify

```sh
gcloud auth login
gcloud auth application-default login
make setup        # choose "Google Cloud": project, region, your email for console access
make cloud-up     # foundation, image build & push (linux/amd64), application
make cloud-verify # checks IAM, services, packets, Firestore, Pub/Sub, Scheduler, smoke inquiry
```

Both Cloud Run services are private (unauthenticated requests return HTTP 403). To open the console locally through an authenticated tunnel, install the proxy component once (`gcloud components install cloud-run-proxy`), then run:

```sh
make cloud-proxy  # opens console at http://127.0.0.1:8011
```

If the project already has a `(default)` Firestore database, import it once before `make cloud-up`:

```sh
cd infra/application && terraform import google_firestore_database.leads "(default)"
```

## Optional features

By default the cloud deployment runs in capture mode with deterministic rule-based extraction: emails are built and stored on the inquiry record without sending real mail or calling Vertex AI. Re-run `make setup` (saved in `infra/application/terraform.tfvars`) to enable:

- **Gemini extraction** (`gemini_model`, e.g. `gemini-3.1-flash-lite`)
- **Talk to an agent** (`talk_to_agent = true` for browser Gemini Live voice)
- **Real Gmail delivery** (`gmail_secret`, which also requires `manager_email` and `gmail_test_recipient`)

## Stopping and cleaning up

| Command | What it does |
|---|---|
| `make cloud-stop` / `make cloud-start` | Pause or resume Cloud Scheduler jobs without destroying resources |
| `make cloud-down` | Destroy Cloud Run, Pub/Sub, and Scheduler (keeps Firestore data and Terraform state) |

## Service accounts and IAM roles

| Account | Roles |
|---|---|
| `leadpulse-api` | `roles/datastore.user`, read on packet bucket, write on `properties/`, `roles/pubsub.publisher`, `roles/aiplatform.user` when voice is enabled. Pinning worker counts from the **Load test** page also requires `roles/run.developer` on `leadpulse-worker`, `roles/iam.serviceAccountUser` on the worker's service account, and `roles/artifactregistry.reader` on the image repository (left out of Terraform by default; without them, load tests use the deployed worker tier). |
| `leadpulse-worker` | `roles/datastore.user`, read on packet bucket, `roles/aiplatform.user` when Gemini is enabled |
| `leadpulse-trigger` | `roles/run.invoker` on both services (used by Pub/Sub push and Cloud Scheduler) |
| Operator (`operator_member`) | `roles/run.invoker` on `leadpulse-api` only |
