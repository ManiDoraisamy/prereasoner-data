variable "project_id" {
  description = "GCP project id. Must already exist and (for auth/RTDB/hosting) be Firebase-enabled — see infra/README.md prerequisites."
  type        = string
}

variable "region" {
  description = "Region for Cloud Run, Artifact Registry and Cloud SQL. web/firebase.json rewrites /api/** to this region, so change both together."
  type        = string
  default     = "us-central1"
}

variable "service_name" {
  description = "Cloud Run service name. web/firebase.json rewrites /api/** to serviceId \"prereasoner-api\", so change both together."
  type        = string
  default     = "prereasoner-api"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{0,22}[a-z0-9]$", var.service_name))
    error_message = "service_name must be 2-24 lowercase letters, digits, or hyphens so derived service-account ids remain valid."
  }
}

variable "image" {
  description = "Immutable engine image reference ending in @sha256:<64 lowercase hex characters>."
  type        = string

  validation {
    condition     = can(regex("@sha256:[0-9a-f]{64}$", var.image))
    error_message = "image must be an immutable registry digest reference, not a mutable tag."
  }
}

variable "artifact_repo" {
  description = "Artifact Registry docker repository name (must match cloudbuild.yaml's _REPO)."
  type        = string
  default     = "prereasoner"
}

variable "sql_instance_name" {
  description = "Cloud SQL instance name. NOTE: Cloud SQL reserves deleted instance names for ~1 week; pick a new name if you destroy and re-apply quickly."
  type        = string
  default     = "prereasoner-world"
}

variable "db_edition" {
  description = "Cloud SQL edition. Must be stated explicitly: when it is omitted the API picks ENTERPRISE_PLUS, which bans shared-core tiers and forces a machine roughly 20x the cost of the one the reference deployment actually runs."
  type        = string
  default     = "ENTERPRISE"

  validation {
    condition     = contains(["ENTERPRISE", "ENTERPRISE_PLUS"], var.db_edition)
    error_message = "db_edition must be ENTERPRISE or ENTERPRISE_PLUS."
  }
}

variable "db_tier" {
  description = "Cloud SQL machine tier. db-g1-small is what chat.prereasoner.com serves the FULL synced world DB + HNSW index from, so it is sufficient for the smaller Community seed; it also keeps a one-click trial near $25/month and avoids the Enterprise Plus capacity shortages that fail installs outright."
  type        = string
  default     = "db-g1-small"
}

variable "db_availability_type" {
  description = "Cloud SQL availability. REGIONAL is the production default because this database contains customer conversation state as well as rebuildable public data; use ZONAL only for disposable development environments."
  type        = string
  default     = "REGIONAL"

  validation {
    condition     = contains(["REGIONAL", "ZONAL"], var.db_availability_type)
    error_message = "db_availability_type must be REGIONAL or ZONAL."
  }
}

variable "rtdb_url" {
  description = "Firebase Realtime Database URL for live trace streaming. Empty disables trace streaming and trace cleanup; PostgreSQL conversation cleanup still runs."
  type        = string
  default     = ""
}

variable "cors_origins" {
  description = "Comma-separated browser origins allowed to call the engine: exact, or with one * for part of a host label (the Sheets sidebar's Apps Script hosts). Empty keeps the API same-origin only."
  type        = string
  default     = ""
}

variable "admin_emails" {
  description = "Comma-separated Firebase-authenticated email allowlist for /api/admin/*. Empty disables admin API access."
  type        = string
  default     = ""
}

variable "api_key_hashes" {
  description = "API keys the OpenAI-compatible chat completions accept (orchestrator/openai_api.py), as \"name:sha256hex\" entries joined by commas: the sha256 of each key, never the key. Empty accepts none."
  type        = string
  default     = ""
}

variable "openai_price_request" {
  description = "USD per chat completions request that GET /v1/models lists for a model router (orchestrator/openai_api.py), as a decimal string; the hosted deployment's is 0.018 (owner, 2026-12-08). Empty lists the model as not ready."
  type        = string
  default     = ""
}

variable "gemini_model" {
  description = "Vertex AI Gemini model id used by the engine and the chat service."
  type        = string
  default     = "gemini-3.8-flash"
}

variable "gemini_location" {
  description = "Vertex AI location of the Gemini model."
  type        = string
  default     = "global"
}

variable "community_seed_uri" {
  description = "Versioned HTTPS URI for the Community Edition database seed artifact. The guided installer passes this to the one-time import job."
  type        = string
  default     = ""

  validation {
    condition     = var.community_seed_uri == "" || can(regex("^https://", var.community_seed_uri))
    error_message = "community_seed_uri must be empty or an HTTPS object URL."
  }
}

variable "community_seed_sha256" {
  description = "SHA-256 checksum of community_seed_uri, used to verify the seed before pg_restore."
  type        = string
  default     = ""

  validation {
    condition     = var.community_seed_sha256 == "" || can(regex("^[0-9a-fA-F]{64}$", var.community_seed_sha256))
    error_message = "community_seed_sha256 must be empty or a 64-character hexadecimal SHA-256."
  }
}

variable "rtdb_trace_retention_days" {
  description = "Days before RTDB reasoning traces are removed by the scheduled cleanup job."
  type        = number
  default     = 7

  validation {
    condition     = var.rtdb_trace_retention_days >= 1 && var.rtdb_trace_retention_days <= 365 && floor(var.rtdb_trace_retention_days) == var.rtdb_trace_retention_days
    error_message = "rtdb_trace_retention_days must be a whole number from 1 through 365."
  }
}

variable "conversation_retention_days" {
  description = "Days of inactivity before a stored conversation and its PostgreSQL schema are deleted."
  type        = number
  default     = 90
  validation {
    condition     = var.conversation_retention_days >= 1 && var.conversation_retention_days <= 3650 && floor(var.conversation_retention_days) == var.conversation_retention_days
    error_message = "conversation_retention_days must be a whole number from 1 through 3650."
  }
}

variable "max_conversations_per_user" {
  description = "Maximum number of durable conversations per authenticated user."
  type        = number
  default     = 1000
  validation {
    condition     = var.max_conversations_per_user >= 1 && var.max_conversations_per_user <= 1000 && floor(var.max_conversations_per_user) == var.max_conversations_per_user
    error_message = "max_conversations_per_user must be a whole number from 1 through 1000."
  }
}

variable "max_conversation_storage_bytes" {
  description = "Maximum stored source-table and workbook-state bytes per authenticated user (1 GiB, engine/config.py)."
  type        = number
  default     = 1073741824
  validation {
    condition     = var.max_conversation_storage_bytes >= 1048576 && floor(var.max_conversation_storage_bytes) == var.max_conversation_storage_bytes
    error_message = "max_conversation_storage_bytes must be a whole number of at least 1 MiB."
  }
}

variable "deterministic_execution_mode" {
  description = "Default shared-plan execution policy: auto prefers bounded Python and falls back to SQL."
  type        = string
  default     = "auto"

  validation {
    condition     = contains(["auto", "python", "sql", "verify"], var.deterministic_execution_mode)
    error_message = "deterministic_execution_mode must be auto, python, sql, or verify."
  }
}

variable "require_current_schema" {
  description = <<-EOT
    Refuse to start an engine revision while the database lacks an application migration its code
    needs, so traffic stays on the previous revision. Turn it on once migrations and grants
    (db.sync.app_migrations, db.reference_grants) run before each image change. A Community install
    bootstraps its database after the first deploy and keeps it off.
  EOT
  type        = bool
  default     = false
}

variable "deterministic_python_row_limit" {
  description = "Maximum estimated and materialized input rows allowed for generated Python execution."
  type        = number
  default     = 10000

  validation {
    condition     = var.deterministic_python_row_limit >= 0 && floor(var.deterministic_python_row_limit) == var.deterministic_python_row_limit
    error_message = "deterministic_python_row_limit must be a non-negative whole number."
  }
}

variable "serving_db_role" {
  description = <<-EOT
    Mandatory least-privilege serving role. Terraform creates this NON-superuser Cloud SQL login
    and points Cloud Run's KB_PG_USER at it. The role still needs the admin-run application
    migration and one-time SQL bootstrap
    (CREATE on the database for runtime conversation/master schemas, chat DML, SELECT on
    `knowledgebase`, and `python -m db.reference_grants` for activated enrichment sources) — see
    infra/README.md §6. Applying with this set changes only the serving credential; it does NOT
    run the bootstrap.
  EOT
  type        = string
  default     = "serving"

  validation {
    condition     = can(regex("^[a-z][a-z0-9_]*$", var.serving_db_role)) && var.serving_db_role != "postgres"
    error_message = "serving_db_role must be a non-postgres lowercase PostgreSQL identifier."
  }
}

variable "deletion_protection" {
  description = "Protect customer-bearing Cloud SQL and Cloud Run resources from accidental deletion."
  type        = bool
  default     = true
}

variable "enrichment_active_datasets" {
  description = <<-EOT
    Deployment allowlist for deterministic reference enrichment — the second of two activation
    keys (the first is per-dataset code approval in engine/enrichment/registry.py). Comma-separated
    code-approved dataset names (e.g. "iana_country"). Empty (default) keeps enrichment OFF: the
    engine serves own-data + world answers exactly as before.
  EOT
  type        = string
  default     = ""
}

variable "min_instances" {
  description = <<-EOT
    Minimum warm engine instances. 2 is the production default: a cold start pulls the image and
    loads the model stacks, about 70 s from instance start to a passing startup probe, image pull
    not included (2026-10-05, on 4 and on 8 vCPU; 3-5 minutes while the retired 7B SQL proposer
    loaded). One heavy question can fill an instance's CPU, and Cloud Run then holds or refuses
    other requests until another instance is up; a second warm instance takes them at once. With
    0, the first question after an idle period waits for a start. The engine runs with CPU always
    allocated (instance-based billing), so each warm 4-CPU/16Gi instance costs about $275 a month at
    list prices. The chat service keeps one warm instance of 1 CPU/1Gi where this is above 0, about
    $53 a month (orchestrator.tf). Use 0 for disposable dev environments. The service grows to at most four instances
    (see main.tf).
  EOT
  type        = number
  default     = 2

  validation {
    condition     = var.min_instances >= 0 && var.min_instances <= 4
    error_message = "min_instances must be 0 to 4: the engine service runs at most four instances (main.tf)."
  }
}

variable "vectors" {
  description = <<-EOT
    The engine's vector source (engine/config.py VECTORS): "gemini-embedding-2", Gemini Embedding 2 on Vertex AI at 768
    dimensions, where the engine runs no model of its own (the default); or "bge-m3", stock bge-m3 and the typed column
    and key heads in the process, on the CPU or the GPU var.gpu names. The image's bundle (engine/data) is built for one
    source and the engine refuses to start on the other.
  EOT
  type        = string
  default     = "gemini-embedding-2"

  validation {
    condition     = contains(["gemini-embedding-2", "bge-m3"], var.vectors)
    error_message = "vectors must be \"gemini-embedding-2\" or \"bge-m3\"."
  }
}

variable "gpu" {
  description = <<-EOT
    The engine's accelerator: "" runs every model on the CPU (the default, and the Community edition); "nvidia-l4" or
    "nvidia-rtx-pro-6000" gives each engine instance one such GPU without zonal redundancy and loads every model onto
    it (DEVICE=cuda, engine/config.py:serving_device), each instance sized at Cloud Run's minimum for it (main.tf
    local.engine_sizes). It needs the image built from the CUDA lock (cloudbuild.yaml
    _ENGINE_LOCK=requirements-gpu.lock.txt), which carries the C compiler Triton builds with. Cloud Run offers no L4 in
    the US (the project's request was refused, 2026-12-12); an RTX Pro 6000 instance (20 vCPU, 80Gi, CPU always
    allocated) costs $2,294.49 a month at us-central1 list prices, against $456.19 for an 8 vCPU / 16Gi CPU instance.
    On a private copy it answered a never-read 2 MB file asked 30 s after the pick in 8.3 s (77.6 s on 8 vCPU) and the
    354-column hospital tab in 24.7 s (155.2 s), the same answers (2026-12-12, DECISIONS.md). The service then runs at
    most gpu_instances instances.
  EOT
  type        = string
  default     = ""

  validation {
    condition     = contains(["", "nvidia-l4", "nvidia-rtx-pro-6000"], var.gpu)
    error_message = "gpu must be \"\" (CPU), \"nvidia-l4\" or \"nvidia-rtx-pro-6000\"."
  }
}

variable "gpu_instances" {
  description = <<-EOT
    The most engine instances a GPU deployment runs, each with one GPU: the project's quota for that GPU in the region
    (a project starts at none). min_instances is held to it.
  EOT
  type        = number
  default     = 1

  validation {
    condition     = var.gpu_instances >= 1 && var.gpu_instances <= 4
    error_message = "gpu_instances must be 1 to 4."
  }
}
