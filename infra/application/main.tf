terraform {
  required_version = ">= 1.6, < 2.0"
  backend "gcs" {}
  required_providers {
    google-beta = {
      source  = "hashicorp/google-beta"
      version = "~> 7.0"
    }
    google = {
      source  = "hashicorp/google"
      version = "~> 7.0"
    }
  }
}
variable "project_id" {
  type    = string
  default = "leadpulse-cu"
}
variable "expected_project_number" {
  type    = string
  default = "825143605547"
}
variable "region" {
  type    = string
  default = "us-central1"
}
variable "image" {
  type = string
  validation {
    condition     = can(regex("@sha256:[0-9a-f]{64}$", var.image))
    error_message = "Supply an immutable Artifact Registry digest."
  }
}
variable "operator_member" {
  type        = string
  description = "IAM member, e.g. user:you@colorado.edu, permitted to use the private API."
}
variable "worker_limit" {
  type    = number
  default = 2
  validation {
    condition     = contains([1, 2, 4, 8], var.worker_limit)
    error_message = "Choose one of the proposal's 1, 2, 4 or 8 worker limits."
  }
}
variable "gemini_model" {
  type    = string
  default = ""
}
variable "gmail_secret" {
  type        = string
  default     = ""
  description = "Optional existing Secret Manager secret ID for authorized-user OAuth JSON."
}
variable "manager_email" {
  type    = string
  default = "manager@example.test"
}
variable "gmail_test_recipient" {
  type    = string
  default = ""
}
variable "twilio_secret" {
  type        = string
  default     = ""
  description = "Optional existing Secret Manager secret ID holding the Twilio auth token. Enables the voice service."
}
variable "twilio_account_sid" {
  type    = string
  default = ""
}
variable "twilio_from_number" {
  type    = string
  default = ""
}
variable "voice_allowed_numbers" {
  type        = string
  default     = ""
  description = "Comma-separated E.164 numbers the agent may call (Twilio trial: your verified numbers)."
}
variable "voice_model" {
  type    = string
  default = "gemini-live-2.5-flash-native-audio"
}
variable "voice_min_instances" {
  type        = number
  default     = 0
  description = "Set to 1 while recording a demo so Twilio's webhooks never wait for a cold start."
}
provider "google-beta" {
  project = var.project_id
  region  = var.region
}
provider "google" {
  project = var.project_id
  region  = var.region
}
data "google_project" "course" {
  project_id = var.project_id
  lifecycle {
    postcondition {
      condition     = tostring(self.number) == var.expected_project_number
      error_message = "Unexpected GCP project number."
    }
  }
}

locals {
  voice = var.twilio_secret != ""
  roles = toset(local.voice ? ["api", "worker", "voice"] : ["api", "worker"])
  # Cloud Run's deterministic URL, so the worker can name the voice service without a cycle.
  voice_url = local.voice ? "https://leadpulse-voice-${data.google_project.course.number}.${var.region}.run.app" : ""
  # Every file of every property packet (lease PDFs, application, manifest.json), uploaded under
  # a content-hashed prefix so a rebuilt packet gets a new path.
  dir     = "${path.module}/../../src/leadpulse/packets"
  packets = fileset(local.dir, "*/*")
  prefix  = "packets/${substr(sha256(join("", [for f in sort(tolist(local.packets)) : filesha256("${local.dir}/${f}")])), 0, 12)}"
}

resource "google_firestore_database" "leads" {
  project         = data.google_project.course.project_id
  name            = "(default)"
  location_id     = var.region
  type            = "FIRESTORE_NATIVE"
  deletion_policy = "ABANDON"
}
resource "google_storage_bucket" "docs" {
  name                        = "${data.google_project.course.project_id}-handbooks-${data.google_project.course.number}"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
}
resource "google_storage_bucket_object" "packet" {
  for_each     = local.packets
  bucket       = google_storage_bucket.docs.name
  name         = "${local.prefix}/${each.key}"
  source       = "${local.dir}/${each.key}"
  content_type = endswith(each.key, ".json") ? "application/json" : "application/pdf"
}
resource "google_pubsub_topic" "tasks" { name = "leadpulse-tasks" }
resource "google_pubsub_topic" "dead" { name = "leadpulse-dead" }
resource "google_pubsub_subscription" "inspect" {
  name  = "leadpulse-inspect"
  topic = google_pubsub_topic.dead.id
}

resource "google_service_account" "app" {
  for_each   = setunion(local.roles, toset(["trigger"]))
  account_id = "leadpulse-${each.key}"
}
resource "google_project_iam_member" "firestore" {
  for_each = local.roles
  project  = data.google_project.course.project_id
  role     = "roles/datastore.user"
  member   = "serviceAccount:${google_service_account.app[each.key].email}"
}
resource "google_storage_bucket_iam_member" "reader" {
  for_each = local.roles
  bucket   = google_storage_bucket.docs.name
  role     = "roles/storage.objectViewer"
  member   = "serviceAccount:${google_service_account.app[each.key].email}"
}
# Property photos: the API uploads and deletes them under properties/ and nowhere else.
resource "google_storage_bucket_iam_member" "photos" {
  bucket = google_storage_bucket.docs.name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${google_service_account.app["api"].email}"
  condition {
    title      = "property-photos"
    expression = "resource.name.startsWith(\"projects/_/buckets/${google_storage_bucket.docs.name}/objects/properties/\")"
  }
}
resource "google_pubsub_topic_iam_member" "publish" {
  for_each = local.voice ? toset(["api", "voice"]) : toset(["api"])
  topic    = google_pubsub_topic.tasks.name
  role     = "roles/pubsub.publisher"
  member   = "serviceAccount:${google_service_account.app[each.key].email}"
}
moved {
  from = google_pubsub_topic_iam_member.publish
  to   = google_pubsub_topic_iam_member.publish["api"]
}
resource "google_secret_manager_secret_iam_member" "twilio" {
  for_each  = local.voice ? toset(["worker", "voice"]) : toset([])
  secret_id = var.twilio_secret
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.app[each.key].email}"
}
resource "google_project_iam_member" "inference" {
  count   = var.gemini_model == "" ? 0 : 1
  project = data.google_project.course.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.app["worker"].email}"
}
# The voice service runs the Gemini Live agent on Vertex AI.
resource "google_project_iam_member" "live" {
  count   = local.voice ? 1 : 0
  project = data.google_project.course.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.app["voice"].email}"
}
resource "google_secret_manager_secret_iam_member" "gmail" {
  for_each  = var.gmail_secret == "" ? toset([]) : local.roles
  secret_id = var.gmail_secret
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.app[each.key].email}"
}

resource "google_cloud_run_v2_service" "service" {
  for_each            = local.roles
  name                = "leadpulse-${each.key}"
  location            = var.region
  deletion_protection = false
  lifecycle {
    precondition {
      condition     = var.gmail_secret == "" || (var.gmail_test_recipient != "" && var.manager_email != "manager@example.test")
      error_message = "Set the two dedicated test mailbox addresses before enabling Gmail."
    }
  }
  template {
    service_account                  = google_service_account.app[each.key].email
    timeout                          = each.key == "voice" ? "900s" : "100s" # a call holds one WebSocket
    max_instance_request_concurrency = each.key == "worker" ? 1 : 20
    scaling {
      min_instance_count = each.key == "voice" ? var.voice_min_instances : 0
      max_instance_count = each.key == "worker" ? var.worker_limit : 2
    }
    containers {
      image = var.image
      resources { limits = { cpu = "1", memory = "1Gi" } }
      dynamic "env" {
        for_each = {
          ROLE                   = each.key, PROFILE = "gcp", GOOGLE_CLOUD_PROJECT = var.project_id,
          TASK_TOPIC             = google_pubsub_topic.tasks.name, HANDBOOK_BUCKET = google_storage_bucket.docs.name,
          HANDBOOK_PREFIX        = local.prefix, DELIVERY_MODE = var.gmail_secret == "" ? "capture" : "gmail",
          GMAIL_CREDENTIALS_FILE = var.gmail_secret == "" ? "" : "/secrets/gmail/authorized.json",
          MANAGER_EMAIL          = var.manager_email, GMAIL_TEST_RECIPIENT = var.gmail_test_recipient,
          LLM_BACKEND            = var.gemini_model == "" ? "fake" : "gemini", GEMINI_MODEL = var.gemini_model,
          TWILIO_ACCOUNT_SID     = var.twilio_account_sid, TWILIO_FROM_NUMBER = var.twilio_from_number,
          VOICE_BASE_URL         = local.voice_url, VOICE_ALLOWED_NUMBERS = var.voice_allowed_numbers,
          VOICE_MODE             = local.voice ? "twilio" : "off", VOICE_ENGINE = "live", VOICE_MODEL = var.voice_model,
          VOICE_PROJECT          = var.project_id
        }
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = local.voice && each.key != "api" ? [1] : []
        content {
          name = "TWILIO_AUTH_TOKEN"
          value_source {
            secret_key_ref {
              secret  = var.twilio_secret
              version = "latest"
            }
          }
        }
      }
      dynamic "volume_mounts" {
        for_each = var.gmail_secret == "" ? [] : [1]
        content {
          name       = "gmail"
          mount_path = "/secrets/gmail"
        }
      }
    }
    dynamic "volumes" {
      for_each = var.gmail_secret == "" ? [] : [1]
      content {
        name = "gmail"
        secret {
          secret = var.gmail_secret
          items {
            version = "latest"
            path    = "authorized.json"
          }
        }
      }
    }
  }
  depends_on = [google_storage_bucket_object.packet, google_secret_manager_secret_iam_member.gmail, google_secret_manager_secret_iam_member.twilio, google_project_iam_member.firestore, google_storage_bucket_iam_member.reader]
}

resource "google_cloud_run_v2_service_iam_member" "trigger" {
  for_each = local.roles
  name     = google_cloud_run_v2_service.service[each.key].name
  location = var.region
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.app["trigger"].email}"
}
# Twilio cannot present a Google identity, so the voice webhooks are public; every request
# must carry a valid X-Twilio-Signature or it is rejected with 403.
resource "google_cloud_run_v2_service_iam_member" "twilio" {
  count    = local.voice ? 1 : 0
  name     = google_cloud_run_v2_service.service["voice"].name
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}
resource "google_cloud_run_v2_service_iam_member" "operator" {
  name     = google_cloud_run_v2_service.service["api"].name
  location = var.region
  role     = "roles/run.invoker"
  member   = var.operator_member
}

# Materialize the Pub/Sub service agent before assigning its first IAM roles.
resource "google_project_service_identity" "pubsub" {
  provider = google-beta
  project  = data.google_project.course.project_id
  service  = "pubsub.googleapis.com"
}
resource "google_service_account_iam_member" "mint" {
  service_account_id = google_service_account.app["trigger"].name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:${google_project_service_identity.pubsub.email}"
}
resource "google_pubsub_topic_iam_member" "dead_publisher" {
  topic  = google_pubsub_topic.dead.name
  role   = "roles/pubsub.publisher"
  member = "serviceAccount:${google_project_service_identity.pubsub.email}"
}
resource "google_pubsub_subscription" "push" {
  name                 = "leadpulse-worker"
  topic                = google_pubsub_topic.tasks.id
  ack_deadline_seconds = 110
  push_config {
    push_endpoint = "${google_cloud_run_v2_service.service["worker"].uri}/tasks"
    oidc_token {
      service_account_email = google_service_account.app["trigger"].email
      audience              = google_cloud_run_v2_service.service["worker"].uri
    }
  }
  dead_letter_policy {
    dead_letter_topic     = google_pubsub_topic.dead.id
    max_delivery_attempts = 10
  }
  retry_policy {
    minimum_backoff = "10s"
    maximum_backoff = "120s"
  }
  depends_on = [google_service_account_iam_member.mint, google_cloud_run_v2_service_iam_member.trigger, google_pubsub_topic_iam_member.dead_publisher]
}
resource "google_pubsub_subscription_iam_member" "dead_subscriber" {
  subscription = google_pubsub_subscription.push.name
  role         = "roles/pubsub.subscriber"
  member       = "serviceAccount:${google_project_service_identity.pubsub.email}"
}
resource "google_cloud_scheduler_job" "maintenance" {
  for_each = var.gmail_secret == "" ? { sweep = "* * * * *" } : { sweep = "* * * * *", gmail-sync = "*/5 * * * *" }
  name     = "leadpulse-${each.key}"
  region   = var.region
  schedule = each.value
  http_target {
    uri         = "${google_cloud_run_v2_service.service["api"].uri}/ops/${each.key}"
    http_method = "POST"
    oidc_token {
      service_account_email = google_service_account.app["trigger"].email
      audience              = google_cloud_run_v2_service.service["api"].uri
    }
  }
  depends_on = [google_cloud_run_v2_service_iam_member.trigger]
}
output "api_url" { value = google_cloud_run_v2_service.service["api"].uri }
output "worker_url" { value = google_cloud_run_v2_service.service["worker"].uri }
output "voice_url" { value = local.voice_url }
