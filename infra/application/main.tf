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
  type        = string
  default     = ""
  description = "Optional safeguard: expected GCP project number (auto-set by leadpulse setup)."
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
variable "talk_to_agent" {
  type        = bool
  default     = false
  description = "Talk to an agent: the API runs Gemini Live voice sessions for the console."
}
variable "voice_model" {
  type    = string
  default = "gemini-live-2.5-flash-native-audio"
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
      condition     = var.expected_project_number == "" || tostring(self.number) == var.expected_project_number
      error_message = "Unexpected GCP project number."
    }
  }
}

locals {
  roles = toset(["api", "worker"])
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
  for_each = toset(["api"])
  topic    = google_pubsub_topic.tasks.name
  role     = "roles/pubsub.publisher"
  member   = "serviceAccount:${google_service_account.app[each.key].email}"
}
moved {
  from = google_pubsub_topic_iam_member.publish
  to   = google_pubsub_topic_iam_member.publish["api"]
}
resource "google_project_iam_member" "inference" {
  count   = var.gemini_model == "" ? 0 : 1
  project = data.google_project.course.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.app["worker"].email}"
}
# Talk to an agent: the API runs the Gemini Live agent on Vertex AI.
resource "google_project_iam_member" "live" {
  count   = var.talk_to_agent ? 1 : 0
  project = data.google_project.course.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.app["api"].email}"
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
    service_account = google_service_account.app[each.key].email
    # A Talk to an agent session holds one WebSocket on the API for up to 9 minutes.
    timeout                          = each.key == "api" && var.talk_to_agent ? "900s" : "100s"
    max_instance_request_concurrency = each.key == "worker" ? 1 : 20
    scaling {
      min_instance_count = 0
      max_instance_count = each.key == "worker" ? var.worker_limit : 2
    }
    containers {
      image = var.image
      resources {
        limits            = { cpu = "1", memory = "512Mi" }
        cpu_idle          = true
        startup_cpu_boost = true
      }
      dynamic "env" {
        for_each = {
          ROLE                   = each.key, PROFILE = "gcp", GOOGLE_CLOUD_PROJECT = var.project_id,
          TASK_TOPIC             = google_pubsub_topic.tasks.name, HANDBOOK_BUCKET = google_storage_bucket.docs.name,
          HANDBOOK_PREFIX        = local.prefix, DELIVERY_MODE = var.gmail_secret == "" ? "capture" : "gmail",
          GMAIL_CREDENTIALS_FILE = var.gmail_secret == "" ? "" : "/secrets/gmail/authorized.json",
          MANAGER_EMAIL          = var.manager_email, GMAIL_TEST_RECIPIENT = var.gmail_test_recipient,
          LLM_BACKEND            = var.gemini_model == "" ? "fake" : "gemini", GEMINI_MODEL = var.gemini_model,
          VOICE_MODE             = var.talk_to_agent ? "browser" : "off", VOICE_MODEL = var.voice_model,
          VOICE_PROJECT          = var.project_id
        }
        content {
          name  = env.key
          value = env.value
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
  depends_on = [google_storage_bucket_object.packet, google_secret_manager_secret_iam_member.gmail, google_project_iam_member.firestore, google_storage_bucket_iam_member.reader]
}

resource "google_cloud_run_v2_service_iam_member" "trigger" {
  for_each = local.roles
  name     = google_cloud_run_v2_service.service[each.key].name
  location = var.region
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.app["trigger"].email}"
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
  for_each = var.gmail_secret == "" ? { sweep = "*/5 * * * *" } : { sweep = "*/5 * * * *", gmail-sync = "*/5 * * * *" }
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
