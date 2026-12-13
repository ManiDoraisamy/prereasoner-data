# Prereasoner GCP deployment — the core Cloud Run engine + one Cloud SQL Postgres.
# The chat service is declared in orchestrator.tf. The guided installer enables the Firebase APIs,
# deploys both Cloud Run services, then publishes the canonical web/ tree in its Cloud Build Hosting
# release stage. Terraform still does not upload static bytes itself because the Firebase provider's
# Hosting-version resource does not support static files.

locals {
  # Gemini is the only external model, and it is always on (engine/llm.py): Vertex AI in this project
  # for the chat service, starter questions and reference generation, authorized by each service
  # account; and the Gemini Developer API's Decisions endpoint for the engine's own-data closed
  # choices, authorized by the API key below (GOOGLE_API_KEY).

  # The engine grows to four CPU instances, or to as many GPU instances as the project's quota holds.
  engine_max_instances = var.gpu != "" ? var.gpu_instances : 4

  # An engine instance's vCPUs and memory, by its accelerator (var.gpu): its CPU limit, the threads its model work runs
  # on (PREREASONER_THREADS, engine/compute.py cpu_threads) and its memory. The container's cgroup quota understates
  # the vCPUs on Cloud Run: 645200/100000 on 8 vCPU, where 8 threads encode 689 tokens a second and 6 encode 556
  # (2026-12-12, DECISIONS.md). On the CPU 8 vCPU and 16Gi (owner, 2026-12-12). A GPU comes with at least Cloud Run's
  # minimum for it: an L4's 4 vCPU and 16Gi, which the CPU's size covers; an RTX Pro 6000's 20 vCPU and 80Gi.
  # With Gemini Embedding 2 (var.vectors) the engine runs no model: its CPU reads workbooks, searches readings and runs
  # SQLite, and 4 vCPU and 8Gi hold it.
  engine_sizes = {
    ""                    = { cpus = "8", memory = "16Gi" }
    "nvidia-l4"           = { cpus = "8", memory = "16Gi" }
    "nvidia-rtx-pro-6000" = { cpus = "20", memory = "80Gi" }
  }
  engine_size = var.vectors == "bge-m3" ? local.engine_sizes[var.gpu] : { cpus = "4", memory = "8Gi" }

  required_apis = [
    "firebase.googleapis.com",           # Firebase project APIs
    "firebasehosting.googleapis.com",    # Firebase Hosting release stage
    "identitytoolkit.googleapis.com",    # Firebase Authentication
    "firebasedatabase.googleapis.com",   # Firebase Realtime Database client
    "run.googleapis.com",                # Cloud Run
    "sqladmin.googleapis.com",           # Cloud SQL
    "secretmanager.googleapis.com",      # DB passwords, attestation key, Gemini API key
    "artifactregistry.googleapis.com",   # engine image
    "cloudbuild.googleapis.com",         # gcloud builds submit
    "iam.googleapis.com",                # dedicated service account
    "cloudscheduler.googleapis.com",     # scheduled conversation and trace retention
    "aiplatform.googleapis.com",         # Vertex AI Gemini
    "generativelanguage.googleapis.com", # Gemini Developer API: the engine's Decisions calls
    "apikeys.googleapis.com",            # the Decisions API key (google_apikeys_key.gemini)
  ]

  image = var.image

  serving_user                  = var.serving_db_role
  serving_secret_id             = google_secret_manager_secret.serving_db_password.secret_id
  dataset_attestation_secret_id = google_secret_manager_secret.dataset_attestation.secret_id
  gemini_api_key_secret_id      = google_secret_manager_secret.gemini_api_key.secret_id
}

resource "google_project_service" "apis" {
  for_each = toset(local.required_apis)

  service            = each.value
  disable_on_destroy = false # leave APIs on at destroy; disabling them can break unrelated workloads
}

# ---------- Artifact Registry (engine image) ----------

resource "google_artifact_registry_repository" "engine" {
  repository_id = var.artifact_repo
  location      = var.region
  format        = "DOCKER"
  description   = "Prereasoner engine images (built via cloudbuild.yaml)"

  depends_on = [google_project_service.apis]
}

# ---------- Cloud SQL: the world database ----------

resource "google_sql_database_instance" "world" {
  name             = var.sql_instance_name
  region           = var.region
  database_version = "POSTGRES_16"

  deletion_protection = var.deletion_protection

  settings {
    tier = var.db_tier
    # Stated explicitly, never inferred: an omitted edition resolves to ENTERPRISE_PLUS, which
    # rejects shared-core tiers and so silently forces a machine ~20x the cost of the one the
    # reference deployment runs -- and whose capacity shortages fail installs outright.
    edition           = var.db_edition
    availability_type = var.db_availability_type
    disk_size         = 20 # GB — full sync is ~2-3 GB (db/README.md §4); 20 GB is comfortable
    disk_autoresize   = true

    backup_configuration {
      enabled                        = true
      point_in_time_recovery_enabled = true
      transaction_log_retention_days = 7
    }


    ip_configuration {
      # Public IP with ZERO authorized networks: nothing can reach it over plain TCP.
      # All access goes through the Cloud SQL connector paths (Cloud Run's /cloudsql
      # unix-socket mount, cloud-sql-proxy for seeding) which authenticate via IAM.
      # This avoids the VPC connector + private-services-access setup that a private-IP
      # instance requires; infra/README.md documents the supported access path.
      ipv4_enabled = true
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_sql_database" "world" {
  name     = "world"
  instance = google_sql_database_instance.world.name
}

resource "random_password" "db" {
  length  = 32
  special = false # keep it copy/paste- and URL-safe for psql/proxy use during seeding
}

# Sets the password of the built-in postgres administration role. It is reserved for
# migrations, extension setup, source synchronization, and grants; Cloud Run never receives it.
resource "google_sql_user" "postgres" {
  name     = "postgres"
  instance = google_sql_database_instance.world.name
  password = random_password.db.result
  # A seeded database leaves hundreds of objects owned by this role, and PostgreSQL refuses to
  # DROP ROLE while any of them exist, so an uninstall failed with "role cannot be dropped
  # because some objects depend on it" and stranded the billable instance (observed 2026-09-16).
  # The instance is destroyed in the same plan and takes its roles with it, so dropping the role
  # first is both unnecessary and impossible.
  deletion_policy = "ABANDON"
}

# ---------- Non-superuser serving role (least privilege) ----------
# The engine always authenticates as this role instead of `postgres`. Cloud SQL's
# google_sql_user is NOT a superuser. Least privilege is
# enforced by a one-time SQL bootstrap (infra/README.md §6), not by Terraform: the role is
# granted CREATE on the database (so serving can still make runtime conversation/master
# schemas), SELECT on the `knowledgebase` schema, chat DML after the admin migration, and
# SELECT-only on activated enrichment sources via `python -m db.reference_grants`. Applying this
# resource alone does NOT run that bootstrap; deployment is not ready until the bootstrap passes.

resource "random_password" "serving" {
  length  = 32
  special = false
}

resource "google_sql_user" "serving" {
  name     = var.serving_db_role
  instance = google_sql_database_instance.world.name
  password = random_password.serving.result
  # Same reason as the postgres role above: the serving role owns the conversation and master
  # schemas it created at runtime, so it cannot be dropped ahead of the instance.
  deletion_policy = "ABANDON"
}

resource "google_secret_manager_secret" "serving_db_password" {
  secret_id = "${var.service_name}-serving-db-password"

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "serving_db_password" {
  secret      = google_secret_manager_secret.serving_db_password.id
  secret_data = random_password.serving.result
}

resource "google_secret_manager_secret_iam_member" "run_serving_db_password" {
  secret_id = google_secret_manager_secret.serving_db_password.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.run.email}"
}

# The engine accepts conversation-derived dataset claims only when the orchestrator signs the exact
# operation list for the authenticated principal. Both services receive this Terraform-owned key;
# browsers and model output never do.
resource "random_password" "dataset_attestation" {
  length  = 64
  special = false
}

resource "google_secret_manager_secret" "dataset_attestation" {
  secret_id = "${var.service_name}-dataset-attestation"

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "dataset_attestation" {
  secret      = google_secret_manager_secret.dataset_attestation.id
  secret_data = random_password.dataset_attestation.result
}

resource "google_secret_manager_secret_iam_member" "run_dataset_attestation" {
  secret_id = google_secret_manager_secret.dataset_attestation.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.run.email}"
}

# The engine's Gemini Developer API key: engine/llm.py:decide calls the Decisions endpoint, which is not
# on Vertex AI and authenticates by key. Terraform creates the key in this project, restricted to that
# API, and keeps it in Secret Manager; only the engine receives it, as GOOGLE_API_KEY. Browsers, the chat
# service, model output and logs never do. A deleted key stays restorable for 30 days, so its id carries
# a suffix that a reinstall in the same project does not reuse.
resource "random_id" "gemini_api_key" {
  byte_length = 4
}

resource "google_apikeys_key" "gemini" {
  name         = "${var.service_name}-gemini-${random_id.gemini_api_key.hex}"
  display_name = "Prereasoner engine: Gemini Decisions API"

  restrictions {
    api_targets {
      service = "generativelanguage.googleapis.com"
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret" "gemini_api_key" {
  secret_id = "${var.service_name}-gemini-api-key"

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "gemini_api_key" {
  secret      = google_secret_manager_secret.gemini_api_key.id
  secret_data = google_apikeys_key.gemini.key_string
}

resource "google_secret_manager_secret_iam_member" "run_gemini_api_key" {
  secret_id = google_secret_manager_secret.gemini_api_key.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.run.email}"
}

# ---------- Secret Manager: DB password ----------

resource "google_secret_manager_secret" "db_password" {
  secret_id = "${var.service_name}-db-password"

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "db_password" {
  secret      = google_secret_manager_secret.db_password.id
  secret_data = random_password.db.result
}

# ---------- Service account for the Cloud Run service ----------

resource "google_service_account" "run" {
  account_id   = "${var.service_name}-run"
  display_name = "Prereasoner engine (Cloud Run)"

  depends_on = [google_project_service.apis]
}

# Cloud SQL connector access (the /cloudsql unix-socket mount authenticates as this SA).
resource "google_project_iam_member" "run_cloudsql" {
  project = var.project_id
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${google_service_account.run.email}"
}

# RTDB trace streaming: engine/trace.py initializes firebase-admin via ADC, so the runtime
# SA needs RTDB access. Also covers Firebase Auth token verification's cert fetch (public,
# but firebase-admin init wants credentials). Scoped to the whole project's RTDB instances.
resource "google_project_iam_member" "run_rtdb" {
  count   = var.rtdb_url != "" ? 1 : 0
  project = var.project_id
  role    = "roles/firebasedatabase.admin"
  member  = "serviceAccount:${google_service_account.run.email}"
}

# Gemini on Vertex AI (engine/llm.py): the engine's reference generation. Always granted.
resource "google_project_iam_member" "run_vertex_ai" {
  project = var.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.run.email}"
}

# The grant was counted while a switch could turn Gemini off; an existing deployment's [0] is the same grant.
moved {
  from = google_project_iam_member.run_vertex_ai[0]
  to   = google_project_iam_member.run_vertex_ai
}

resource "google_secret_manager_secret_iam_member" "sync_db_password" {
  secret_id = google_secret_manager_secret.db_password.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.sync.email}"
}

# ---------- Cloud Run v2: the engine ----------

resource "google_cloud_run_v2_service" "api" {
  name                = var.service_name
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = var.deletion_protection

  # The warm instances belong to the service, not to a revision: Cloud Run divides them among the revisions that
  # take traffic, so a release's tagged revision at 0% keeps none warm. A revision-level minimum stays with every
  # tagged revision; a tag left on the previous release kept two idle engines running (infra/README.md).
  scaling {
    min_instance_count = min(var.min_instances, local.engine_max_instances) # default 2: see the variable
  }

  template {
    service_account = google_service_account.run.email
    # The second generation: the engine's model work is CPU-bound (bge-m3), and there an 8-vCPU instance's quota is
    # one it reads (engine/compute.py cpu_threads). The 2 MB childcare file's table preparation took 63.9 s at 8 vCPU
    # in the first generation and 41.6 s in the second (2026-12-12, DECISIONS.md).
    execution_environment = "EXECUTION_ENVIRONMENT_GEN2"

    scaling {
      min_instance_count = 0
      # Questions run in parallel in an instance (engine/request_state.py), and Cloud Run adds
      # instances, up to four, when those running are busy: at 60% of the request limit below or
      # 60% CPU. A new instance passes its startup probe about 70 s after it starts (2026-10-05, on
      # 4 and on 8 vCPU). Four instances of two requests hold at most 24 database connections (a
      # request holds up to three: resolution, world query, deterministic run), within the 47 the
      # db-g1-small instance serves beside its reserved ones.
      max_instance_count = local.engine_max_instances
    }

    # The hosted edition's accelerator (variables.tf: gpu); none on the Community edition's CPU.
    dynamic "node_selector" {
      for_each = var.gpu != "" ? [var.gpu] : []
      content {
        accelerator = node_selector.value
      }
    }
    gpu_zonal_redundancy_disabled = var.gpu != "" ? true : null

    # The requests an instance serves at once: a question, and the short catalog, master-data and
    # health requests beside it. Questions in one instance share its CPU and the interpreter lock:
    # three at once on one 4-vCPU instance answered 1.14 times as many questions per minute as one at
    # a time, each 2.3 times slower, and while one heavy question filled the CPU Cloud Run refused
    # other requests with 429 "no available instance" (2026-10-06). Two per instance, with two warm,
    # answered three parallel streams 94 of 94 with no 429.
    max_instance_request_concurrency = 2
    timeout                          = "3600s" # Cloud Run's longest: engine/request_deadline.py SECONDS fits inside it
    # A chat turn's engine calls go to one instance where it can: the turn's client keeps Cloud Run's affinity cookie,
    # so the query finds the reading its prefetch made there (engine/server.py start_prefetch). Best effort: an
    # instance that is busy or gone sends the query elsewhere, which reads the question itself.
    session_affinity = true

    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [google_sql_database_instance.world.connection_name]
      }
    }

    containers {
      image = local.image

      # Sizing: 8 vCPU / 16Gi (owner, 2026-12-12). A workbook's first question encodes its cells with stock bge-m3,
      # whose forward passes run at the CPU's peak: on Cloud Run 4 vCPU encoded 343-470 tokens a second and 8 vCPU
      # 689-701 (probe jobs, 2026-12-12; DECISIONS.md). In the readers' time 4 vCPU answered within 3% of 8 (2026-10-05).
      # The Decisions path loads stock bge-m3 in float32 (2.3 GB; DECISIONS.md, 2026-11-20): its replay process
      # committed about 4.0 GB with its caches (the stock reader's text vectors, prepared workbooks); 16Gi leaves headroom
      # for request-time tensors, 10 MB request bodies, and the in-memory SQLite copies of uploaded sheets, for three
      # requests at once.
      resources {
        limits = merge({
          cpu    = local.engine_size.cpus
          memory = local.engine_size.memory
        }, var.gpu != "" ? { "nvidia.com/gpu" = "1" } : {})
        cpu_idle          = false # CPU always allocated (instance-based billing; a GPU requires it)
        startup_cpu_boost = true  # model load is CPU-bound; boost cuts cold-start time
      }

      ports {
        container_port = 8080
      }

      volume_mounts {
        name       = "cloudsql"
        mount_path = "/cloudsql"
      }

      # A KB_PG_HOST starting with "/" makes the engine use the unix socket (no port/ssl).
      env {
        name  = "KB_PG_HOST"
        value = "/cloudsql/${google_sql_database_instance.world.connection_name}"
      }
      env {
        name  = "APP_ENV"
        value = "production"
      }
      env {
        name  = "PREREASONER_THREADS"
        value = local.engine_size.cpus
      }
      # The vector source (engine/config.py VECTORS): the bundle names its own, and the engine refuses another.
      env {
        name  = "VECTORS"
        value = var.vectors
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
      # Gemini on Vertex AI in this project, authorized by the service account (run_vertex_ai).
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
      env {
        name  = "GEMINI_LOCATION"
        value = var.gemini_location
      }
      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }
      # The Gemini Developer API key the engine's Decisions calls send (google_apikeys_key.gemini).
      env {
        name = "GOOGLE_API_KEY"
        value_source {
          secret_key_ref {
            secret  = local.gemini_api_key_secret_id
            version = "latest"
          }
        }
      }
      env {
        name  = "CORS_ORIGINS"
        value = var.cors_origins
      }
      env {
        name  = "ADMIN_EMAILS"
        value = var.admin_emails
      }
      env {
        name  = "CONVERSATION_RETENTION_DAYS"
        value = tostring(var.conversation_retention_days)
      }
      env {
        name  = "MAX_CONVERSATIONS_PER_USER"
        value = tostring(var.max_conversations_per_user)
      }
      env {
        name  = "MAX_CONVERSATION_STORAGE_BYTES"
        value = tostring(var.max_conversation_storage_bytes)
      }
      env {
        name  = "DETERMINISTIC_EXECUTION_MODE"
        value = var.deterministic_execution_mode
      }
      env {
        name  = "DETERMINISTIC_PYTHON_ROW_LIMIT"
        value = tostring(var.deterministic_python_row_limit)
      }
      env {
        name  = "KB_PG_DB"
        value = google_sql_database.world.name
      }
      env {
        name  = "KB_PG_USER"
        value = local.serving_user
      }
      env {
        name = "KB_PG_PASSWORD"
        value_source {
          secret_key_ref {
            secret  = local.serving_secret_id
            version = "latest"
          }
        }
      }
      # Deterministic reference-enrichment deployment allowlist (empty = enrichment OFF). The
      # engine still requires per-dataset code approval in the registry; this is the 2nd key.
      env {
        name  = "ENRICHMENT_ACTIVE_DATASETS"
        value = var.enrichment_active_datasets
      }
      env {
        name  = "DEVICE"
        value = var.gpu != "" ? "cuda" : "cpu"
      }
      # The engine refuses to start on a database missing a migration its code needs, so traffic stays
      # on the previous revision (engine/server.py:require_current_schema).
      env {
        name  = "REQUIRE_CURRENT_SCHEMA"
        value = var.require_current_schema ? "1" : "0"
      }
      dynamic "env" {
        for_each = var.rtdb_url != "" ? [var.rtdb_url] : []
        content {
          name  = "RTDB_URL"
          value = env.value
        }
      }

      # /healthz reports ok only once every model finished loading. Give the cold start Cloud
      # Run's maximum startup budget (period x threshold <= 600s): an autoscaled instance can
      # wait 1.5-2 minutes for the image before loading starts, then load for 2-4 minutes, so a
      # 5-minute budget killed healthy scale-out instances in production (observed 2026-09-23).
      startup_probe {
        http_get {
          path = "/healthz"
        }
        initial_delay_seconds = 10
        period_seconds        = 10
        timeout_seconds       = 5
        failure_threshold     = 60
      }
    }
  }

  # Single-version production policy: route all requests to the latest ready revision.
  # This keeps the deployed image and Terraform source of truth aligned without a canary split.
  traffic {
    percent = 100
    type    = "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST"
  }

  # A release deploys its revision with `gcloud run deploy --no-traffic --tag`, then moves traffic to it with
  # infra/shift_traffic.sh, which removes every other revision's tag
  # (infra/README.md, "Releases deploy revisions with gcloud"). gcloud names the revision, stamps its client and
  # adds the tag; those belong to the release, not to this file, so a plan does not undo them. Cloud Run refuses
  # a template change that reuses an existing revision's name, so a template change on a gcloud-deployed service
  # is made with gcloud too.
  lifecycle {
    ignore_changes = [client, client_version, template[0].revision, traffic]
  }

  depends_on = [
    google_project_service.apis,
    google_secret_manager_secret_version.db_password,
    # Ensure the serving secret and access exist before the service references them.
    google_secret_manager_secret_version.serving_db_password,
    google_secret_manager_secret_iam_member.run_serving_db_password,
    google_secret_manager_secret_version.dataset_attestation,
    google_secret_manager_secret_iam_member.run_dataset_attestation,
    google_secret_manager_secret_version.gemini_api_key,
    google_secret_manager_secret_iam_member.run_gemini_api_key,
    google_project_iam_member.run_vertex_ai,
  ]
}

# Unauthenticated invocations are intentional: authentication happens at the APPLICATION
# layer (engine/auth.py verifies Firebase ID tokens on /api/reason and /api/knowledge;
# /api/dimension also verifies the Firebase token before running the taxonomy model. Firebase Hosting's /api/** rewrite
# also requires the service to accept unauthenticated calls.
resource "google_cloud_run_v2_service_iam_member" "invoker" {
  name     = google_cloud_run_v2_service.api.name
  location = google_cloud_run_v2_service.api.location
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# One scheduled retention owner deletes expired PostgreSQL conversations and, when configured,
# expired RTDB traces. It runs the same immutable engine image as serving.
resource "google_cloud_run_v2_job" "retention_cleanup" {
  name                = "${var.service_name}-retention-cleanup"
  location            = var.region
  deletion_protection = false # stateless cleanup runner; the retained data lives in PostgreSQL/RTDB, not the job

  template {
    template {
      service_account = google_service_account.run.email
      timeout         = "900s"

      containers {
        image   = local.image
        command = ["python", "-m", "engine.retention_cleanup"]
        volume_mounts {
          name       = "cloudsql"
          mount_path = "/cloudsql"
        }
        env {
          name  = "KB_PG_HOST"
          value = "/cloudsql/${google_sql_database_instance.world.connection_name}"
        }
        env {
          name  = "KB_PG_DB"
          value = google_sql_database.world.name
        }
        env {
          name  = "KB_PG_USER"
          value = local.serving_user
        }
        env {
          name = "KB_PG_PASSWORD"
          value_source {
            secret_key_ref {
              secret  = local.serving_secret_id
              version = "latest"
            }
          }
        }
        env {
          name  = "RTDB_TRACE_RETENTION_DAYS"
          value = tostring(var.rtdb_trace_retention_days)
        }
        env {
          name  = "CONVERSATION_RETENTION_DAYS"
          value = tostring(var.conversation_retention_days)
        }
        dynamic "env" {
          for_each = var.rtdb_url != "" ? [var.rtdb_url] : []
          content {
            name  = "RTDB_URL"
            value = env.value
          }
        }
      }

      volumes {
        name = "cloudsql"
        cloud_sql_instance {
          instances = [google_sql_database_instance.world.connection_name]
        }
      }
    }
  }

  # A release moves the job to its image with gcloud, which stamps its client (as on the engine service).
  lifecycle {
    ignore_changes = [client, client_version]
  }

  depends_on = [
    google_project_service.apis,
    google_project_iam_member.run_cloudsql,
    google_secret_manager_secret_iam_member.run_serving_db_password,
    google_secret_manager_secret_version.serving_db_password,
    google_project_iam_member.run_rtdb,
  ]
}

resource "google_cloud_run_v2_job_iam_member" "retention_cleanup_invoker" {
  name     = google_cloud_run_v2_job.retention_cleanup.name
  location = google_cloud_run_v2_job.retention_cleanup.location
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.run.email}"
}

resource "google_cloud_scheduler_job" "retention_cleanup" {
  name      = "${var.service_name}-retention-cleanup"
  region    = var.region
  schedule  = "17 3 * * *"
  time_zone = "Etc/UTC"

  http_target {
    uri         = "https://run.googleapis.com/apis/run.googleapis.com/v2/projects/${var.project_id}/locations/${var.region}/jobs/${google_cloud_run_v2_job.retention_cleanup.name}:run"
    http_method = "POST"
    oauth_token {
      service_account_email = google_service_account.run.email
    }
  }

  depends_on = [google_cloud_run_v2_job_iam_member.retention_cleanup_invoker]
}

moved {
  from = google_cloud_run_v2_job.trace_cleanup[0]
  to   = google_cloud_run_v2_job.retention_cleanup
}

moved {
  from = google_cloud_run_v2_job_iam_member.trace_cleanup_invoker[0]
  to   = google_cloud_run_v2_job_iam_member.retention_cleanup_invoker
}

moved {
  from = google_cloud_scheduler_job.trace_cleanup[0]
  to   = google_cloud_scheduler_job.retention_cleanup
}

# ---------- Scheduled ECB rates refresh ----------
# The exchange-rate world table is only correct for CARRY_FORWARD_DAYS past its last build
# (db/sync/build_exchange_rate.py), so it is rebuilt daily from the SAME immutable engine image
# the service runs — data pipeline and serving code are one artifact. 16:30 UTC is safely after
# the ECB's ~16:00 CET reference-rate publication in both DST regimes. Live since 2026-08-26
# (created imperatively first; this block codifies it).

resource "google_service_account" "sync" {
  account_id   = "${var.service_name}-sync"
  display_name = "Prereasoner privileged source synchronization"

  depends_on = [google_project_service.apis]
}

resource "google_project_iam_member" "sync_cloudsql" {
  project = var.project_id
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${google_service_account.sync.email}"
}

resource "google_cloud_run_v2_job" "ecb_rates_refresh" {
  name                = "${var.service_name}-ecb-rates-refresh"
  location            = var.region
  deletion_protection = false # stateless projection rebuild; the source ledger is the durable record

  template {
    template {
      service_account = google_service_account.sync.email
      timeout         = "1800s"
      max_retries     = 1

      volumes {
        name = "cloudsql"
        cloud_sql_instance {
          instances = [google_sql_database_instance.world.connection_name]
        }
      }

      containers {
        image   = local.image
        command = ["bash", "-c", "python -m db.sync.sources.ecb.sync && python -m db.sync.build_exchange_rate"]

        resources {
          limits = {
            cpu    = "1"
            memory = "2Gi"
          }
        }

        volume_mounts {
          name       = "cloudsql"
          mount_path = "/cloudsql"
        }

        env {
          name  = "KB_PG_HOST"
          value = "/cloudsql/${google_sql_database_instance.world.connection_name}"
        }
        env {
          name  = "KB_PG_DB"
          value = google_sql_database.world.name
        }
        # The sync needs DDL + TRUNCATE on its own schemas (ecb, knowledgebase.exchange_rate),
        # which the least-privilege serving role deliberately lacks; db/sync/_conn.py honors
        # SYNC_PG_* overrides, so the job authenticates as the admin role.
        env {
          name  = "SYNC_PG_USER"
          value = "postgres"
        }
        env {
          name = "SYNC_PG_PASSWORD"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.db_password.secret_id
              version = "latest"
            }
          }
        }
      }
    }
  }

  # A release moves the job to its image with gcloud, which stamps its client (as on the engine service).
  lifecycle {
    ignore_changes = [client, client_version]
  }

  depends_on = [
    google_secret_manager_secret_version.db_password,
    google_secret_manager_secret_iam_member.sync_db_password,
    google_project_iam_member.sync_cloudsql,
  ]
}

resource "google_cloud_scheduler_job" "ecb_rates_refresh" {
  name      = "${var.service_name}-ecb-rates-refresh-daily"
  region    = var.region
  schedule  = "30 16 * * *"
  time_zone = "Etc/UTC"

  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/projects/${var.project_id}/locations/${var.region}/jobs/${google_cloud_run_v2_job.ecb_rates_refresh.name}:run"

    oauth_token {
      service_account_email = google_service_account.run.email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_cloud_run_v2_job_iam_member" "ecb_rates_refresh_invoker" {
  name     = google_cloud_run_v2_job.ecb_rates_refresh.name
  location = google_cloud_run_v2_job.ecb_rates_refresh.location
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.run.email}"
}
