# Deploy LeadPulse to Google Cloud

LeadPulse deploys cleanly to Google Cloud via Terraform (`infra/foundation` + `infra/application`), wrapped into single-command `make` targets. You can deploy to the default course project (`leadpulse-cu`) or customize any GCP project during `make setup`.

## Cloud architecture & lifecycle

```mermaid
flowchart LR
    Setup["make setup"] -->|"writes *.tfvars"| Found["infra/foundation (APIs, tfstate GCS, Artifact Registry)"]
    Found -->|"make cloud-up"| Build["Docker build (linux/amd64) + push digest"]
    Build --> App["infra/application (Firestore, GCS packets, Pub/Sub, Cloud Run, Scheduler)"]
    App --> Use["make cloud-proxy (127.0.0.1:8011) / make cloud-verify"]
    Use -->|"Pause idle scheduler"| Stop["make cloud-stop / make cloud-start"]
    Use -->|"Full app teardown"| Down["make cloud-down (keeps Firestore & tfstate)"]
```

## Quick commands

```sh
make setup         # Interactive wizard: select GCP project, region, operator email, optional AI/Gmail
make cloud-up      # Authenticate check -> foundation -> build/push image -> Terraform apply
make cloud-proxy   # Open the private console locally at http://127.0.0.1:8011
make cloud-verify  # Check IAM, Cloud Run, GCS packets, Firestore, Pub/Sub, Scheduler & smoke test
make cloud-stop    # Pause Cloud Scheduler jobs (cuts idle requests without destroying infra)
make cloud-down    # Destroy Cloud Run, Pub/Sub & Scheduler (Firestore & tfstate bucket preserved)
```

For CI or non-interactive runs, use `uv run leadpulse cloud up --non-interactive` and `uv run leadpulse cloud down --yes`.

## Terraform configuration (`infra/application/terraform.tfvars`)

| Variable | Default | Description |
|---|---|---|
| `project_id` | `leadpulse-cu` | Target GCP project ID (must have billing enabled) |
| `expected_project_number` | `""` | Optional project-number safeguard (auto-populated by `make setup`) |
| `region` | `us-central1` | Deployment region |
| `operator_member` | *(required)* | IAM member granted `run.invoker` on `leadpulse-api` (`user:you@domain`) |
| `worker_limit` | `2` | Max Cloud Run worker instances (`1`, `2`, `4`, or `8`) |
| `gemini_model` | `""` | Set to e.g. `gemini-3.1-flash-lite` to enable Vertex AI extraction |
| `talk_to_agent` | `false` | Enables Gemini Live voice sessions on the API (`900s` timeout + `aiplatform.user`) |
| `gmail_secret` | `""` | Secret Manager secret ID with OAuth JSON; enables `DELIVERY_MODE=gmail` |
| `manager_email` / `gmail_test_recipient` | `manager@example.test` / `""` | Dedicated test mailboxes (both required when `gmail_secret` is set) |

## Notes

- **Private by default**: Both `leadpulse-api` and `leadpulse-worker` reject unauthenticated traffic (`403`). Use `make cloud-proxy` (requires `gcloud components install cloud-run-proxy`) or `Authorization: Bearer $(gcloud auth print-identity-token)`.
- **Existing default Firestore database**: If your target GCP project already has a `(default)` Firestore Native database, import it once into `infra/application` before `make cloud-up`:
  ```sh
  cd infra/application && terraform import google_firestore_database.leads "(default)"
  ```
- **Email & cost safety**: Without `gmail_secret` and `gemini_model`, cloud deployments run in `capture` mode with deterministic extraction ([cost estimates](../docs/evidence/cost.md)).
