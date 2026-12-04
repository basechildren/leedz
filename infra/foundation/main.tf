terraform {
  required_version = ">= 1.6, < 2.0"
  required_providers {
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

provider "google" {
  project = var.project_id
  region  = var.region
}

data "google_project" "course" {
  project_id = var.project_id
  lifecycle {
    postcondition {
      condition     = var.expected_project_number == "" || tostring(self.number) == var.expected_project_number
      error_message = "Unexpected GCP project number. Check the deployment target."
    }
  }
}

resource "google_project_service" "api" {
  for_each = toset([
    "artifactregistry.googleapis.com", "cloudbuild.googleapis.com", "run.googleapis.com",
    "firestore.googleapis.com", "pubsub.googleapis.com", "storage.googleapis.com",
    "iam.googleapis.com", "cloudscheduler.googleapis.com", "logging.googleapis.com",
    "aiplatform.googleapis.com", "secretmanager.googleapis.com",
  ])
  project            = data.google_project.course.project_id
  service            = each.value
  disable_on_destroy = false
}

resource "google_storage_bucket" "state" {
  name                        = "${data.google_project.course.project_id}-tfstate-${data.google_project.course.number}"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  versioning { enabled = true }
  lifecycle { prevent_destroy = true }
  depends_on = [google_project_service.api]
}

resource "google_artifact_registry_repository" "application" {
  location      = var.region
  repository_id = "leadpulse"
  format        = "DOCKER"
  depends_on    = [google_project_service.api]
}

output "state_bucket" { value = google_storage_bucket.state.name }
output "image_repository" {
  value = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.application.repository_id}/app"
}
