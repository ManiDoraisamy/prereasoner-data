# The Gemini orchestrator chat backend (prereasoner-chat) — docs/MCP.md.
#
# A SECOND, lightweight Cloud Run service alongside the engine (google_cloud_run_v2_service.api in
# main.tf). It calls the engine over HTTP and Vertex AI Gemini in this project; it does NOT touch
# Postgres. Its SA receives only Vertex AI access, RTDB access when configured, and the shared
# attestation key. It never receives the engine's Gemini Developer API key.
#
# The guided deployer performs the complete order in one install:
#   1. build and push the tests-gated chat image;
#   2. apply this module with enable_orchestrator=true and the immutable image digest; and
#   3. submit the canonical web/ tree to Firebase Hosting from Cloud Build.
# Advanced raw Terraform users may still apply this module independently and publish Hosting separately.

variable "enable_orchestrator" {
  description = "Create the third-party chat orchestrator and its secret/IAM resources. The guided installer always enables this service."
  type        = bool
  default     = false
}

variable "chat_service_name" {
  description = "Cloud Run service name for the orchestrator. web/firebase.json rewrites /chat to this serviceId, so change both together."
  type        = string
  default     = "prereasoner-chat"
}

variable "chat_image" {
  description = "Immutable orchestrator image digest. Required when enable_orchestrator=true."
  type        = string
  default     = ""

  validation {
    condition     = !var.enable_orchestrator || can(regex("@sha256:[0-9a-f]{64}$", var.chat_image))
    error_message = "chat_image must be an immutable digest when the orchestrator is enabled."
  }
}

# ---------- Service account for the orchestrator ----------
resource "google_service_account" "chat_run" {
  count        = var.enable_orchestrator ? 1 : 0
  account_id   = "${var.chat_service_name}-run"
  display_name = "Prereasoner orchestrator (Cloud Run)"
  depends_on   = [google_project_service.apis]
}

resource "google_project_iam_member" "chat_vertex_ai" {
  count   = var.enable_orchestrator ? 1 : 0
  project = var.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.chat_run[0].email}"
}

resource "google_secret_manager_secret_iam_member" "chat_dataset_attestation" {
  count     = var.enable_orchestrator ? 1 : 0
  secret_id = google_secret_manager_secret.dataset_attestation.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.chat_run[0].email}"
}

# The orchestrator streams turn traces (status, calls, reply, conversation_id) to RTDB.
resource "google_project_iam_member" "chat_rtdb" {
  count   = var.enable_orchestrator && var.rtdb_url != "" ? 1 : 0
  project = var.project_id
  role    = "roles/firebasedatabase.admin"
  member  = "serviceAccount:${google_service_account.chat_run[0].email}"
}

# ---------- Cloud Run v2: the orchestrator ----------
resource "google_cloud_run_v2_service" "chat" {
  count               = var.enable_orchestrator ? 1 : 0
  name                = var.chat_service_name
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = var.deletion_protection

  # One warm instance wherever the engine keeps any (var.min_instances): with none, the first question after a quiet
  # spell waited about 30 s for two starts of 16 to 18 s (2026-12-29). It belongs to the service, as the engine's do
  # (main.tf): a release's tagged revision at 0% keeps none warm.
  scaling {
    min_instance_count = var.min_instances > 0 ? 1 : 0
  }

  template {
    service_account = google_service_account.chat_run[0].email

    scaling {
      min_instance_count = 0
      max_instance_count = 3
    }

    # I/O-bound (calls Gemini + the engine), unlike the model-locked engine, so a higher
    # per-instance concurrency is appropriate. Calls share one in-process HTTP client per turn.
    max_instance_request_concurrency = 20
    timeout                          = "3600s" # a turn waits for the engine's longest reply (engine/request_deadline.py) and the model's rounds

    containers {
      image = var.chat_image

      resources {
        limits = {
          cpu    = "1"
          memory = "1Gi"
        }
      }

      # Cloud Run sets PORT; the Dockerfile CMD binds ORCH_PORT=$PORT. Pin container_port so PORT=8090.
      ports {
        container_port = 8090
      }

      env {
        name  = "GEMINI_MODEL"
        value = var.gemini_model
      }
      # The API keys an OpenAI-compatible chat completions request may carry (engine/auth.py), as their hashes:
      # both services verify the key, the chat service as the turn's caller and the engine as its principal.
      env {
        name  = "PREREASONER_API_KEYS"
        value = var.api_key_hashes
      }
      # The price per request the model router's feed lists (orchestrator/openai_api.py models_feed); unset, the model
      # is listed as not ready.
      env {
        name  = "OPENAI_PRICE_REQUEST"
        value = var.openai_price_request
      }
      env {
        name  = "GEMINI_LOCATION"
        value = var.gemini_location
      }
      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }
      env {
        name  = "APP_ENV"
        value = "production"
      }
      env {
        name = "DATASET_ATTESTATION_KEY"
        value_source {
          secret_key_ref {
            secret  = local.dataset_attestation_secret_id
            version = "latest"
          }
        }
      }
      # The engine's own Cloud Run URL (server-to-server). The forwarded Firebase token authenticates
      # /api/reason at the app layer; the engine allows unauthenticated invocations at the network layer.
      env {
        name  = "ENGINE_BASE_URL"
        value = google_cloud_run_v2_service.api.uri
      }
      # Live turn streaming (/runs/{uid}/{turnId}); empty disables and the browser falls back to
      # the /chat HTTP body — same contract as the engine's RTDB_URL.
      dynamic "env" {
        for_each = var.rtdb_url != "" ? [var.rtdb_url] : []
        content {
          name  = "RTDB_URL"
          value = env.value
        }
      }

      # Readiness imports the engine client the turns use and verifies Gemini is configured and the
      # attestation key is present, which a shallow liveness probe cannot see.
      startup_probe {
        http_get {
          path = "/readyz"
        }
        initial_delay_seconds = 5
        period_seconds        = 5
        timeout_seconds       = 5
        failure_threshold     = 12
      }
    }
  }

  # Released with gcloud as the engine is (main.tf, google_cloud_run_v2_service.api): the revision's name, client
  # stamp and tags belong to the release. Traffic is not declared here, so the release owns it already.
  lifecycle {
    ignore_changes = [client, client_version, template[0].revision]
  }

  depends_on = [
    google_project_service.apis,
    google_project_iam_member.chat_vertex_ai,
    google_secret_manager_secret_iam_member.chat_dataset_attestation,
    google_secret_manager_secret_version.dataset_attestation,
  ]
}

# Unauthenticated at the network layer: Firebase Hosting's /chat rewrite calls it anonymously, and auth
# happens at the application layer (the browser's Firebase ID token flows through to the engine).
resource "google_cloud_run_v2_service_iam_member" "chat_invoker" {
  count    = var.enable_orchestrator ? 1 : 0
  name     = google_cloud_run_v2_service.chat[0].name
  location = google_cloud_run_v2_service.chat[0].location
  role     = "roles/run.invoker"
  member   = "allUsers"
}

output "chat_url" {
  description = "The orchestrator's Cloud Run URL."
  value       = var.enable_orchestrator ? google_cloud_run_v2_service.chat[0].uri : null
}
