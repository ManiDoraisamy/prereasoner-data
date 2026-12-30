# infra/ — deploying Prereasoner to Google Cloud

For a new, isolated Community Edition project, the supported guided path is
[`deploy/gcp/deploy.sh`](../deploy/gcp/README.md). It provisions a private state bucket, builds the
public source and weights in the caller's project, applies a cost-reduced profile, and runs the
minimal database bootstrap. The manual production procedure below remains for existing managed
deployments and advanced operators.

Terraform creates the core Cloud Run engine (`prereasoner-api`), Cloud SQL Postgres,
Artifact Registry, secrets, and runtime identity. A separate third-party chat orchestrator remains
available as an advanced Terraform option (`enable_orchestrator=false` by default), while the
guided installer always enables it. Terraform enables the Firebase APIs; the guided Cloud Build release
prepares Firebase Hosting and publishes the `web/public` CDN files after the Cloud Run revisions exist.

## Architecture

```
browser ── Firebase Hosting (web/) ── /api/** rewrite ──> Cloud Run "prereasoner-api"
   │                                                        │ 16Gi / 8 vCPU, up to 4 instances
   │                                                        │ (min_instances 2 by default, or 0)
   ├── Firebase Auth (ID tokens, verified in-app)           │ unix socket /cloudsql/...
   └── Firebase RTDB  (live trace stream, optional) <───────┤
                                            Cloud SQL Postgres 16 (pgvector) "world"
```

- Cloud SQL has a public IP with **zero authorized networks**: unreachable over plain
  TCP; all access is via the IAM-authenticated connector (Cloud Run's `/cloudsql`
  socket, `cloud-sql-proxy` for seeding). No VPC connector needed.
- Cloud SQL defaults to regional high availability because it stores customer conversations
  and saved state in addition to rebuildable public reference data. Set
  `db_availability_type=ZONAL` only for disposable development environments.
- Cloud Run allows **unauthenticated invocations on purpose** — auth is application
  level (Firebase ID tokens verified by `engine/auth.py`), and the Hosting rewrite
  requires it.

## Prerequisites

- `gcloud` (authenticated: `gcloud auth login && gcloud config set project <PROJECT>`) and
  Terraform >= 1.5 (CI uses 1.15.8 and the checked-in provider lock). The guided installer runs
  the Firebase CLI inside Cloud Build; it is not required on the operator's machine.
- A GCP project with billing enabled.
- The guided installer enables the Firebase APIs, adds Firebase to the selected project when possible,
  creates the deployment-scoped Hosting site and Web app, enables anonymous sign-in, authorizes that
  site's domains, and publishes the static release in Cloud Build — so a Community install needs no
  Firebase console work. An account that has never accepted the Firebase Terms may still be asked to
  do so once. Enabling the **Google** sign-in provider, and authorizing a custom domain, remain
  operator-owned settings: that provider needs an OAuth client, which no public API can create for a
  project outside an organization. Hosting rewrites to Cloud Run require the **Blaze**
  (pay-as-you-go) plan.
- A full working copy **including the model weights** in `engine/data/` (`encoder.pt`,
  `encoder_meta.pt`, `anchor_assignment.npz`, `primitives.npz`, `qwen_lora/`). They are
  gitignored; a bare clone builds an image that exits at
  startup with instructions. See `engine/data/README.md`.

## Deploy (two-step: build, then apply)

### 1. Build + push the engine image

Terraform consumes an immutable image digest; it does not build. From the repo root:

```bash
gcloud services enable cloudbuild.googleapis.com artifactregistry.googleapis.com
python -m engine.fetch_weights
python deploy/gcp/build_context.py --output /tmp/prereasoner-engine-build
gcloud builds submit /tmp/prereasoner-engine-build \
  --config /tmp/prereasoner-engine-build/cloudbuild.yaml
```

The build's offline gate and product suite send their own-data questions to the Decisions API, so the build reads
the engine's Gemini API key from Secret Manager (`<service>-gemini-api-key`, cloudbuild.yaml `_GEMINI_SECRET`).
Create it first and let the build read it (`deploy/gcp/deploy.sh` does both):

```bash
terraform -chdir=infra apply -target=google_secret_manager_secret_version.gemini_api_key
gcloud secrets add-iam-policy-binding prereasoner-api-gemini-api-key \
  --member="serviceAccount:$(gcloud builds get-default-service-account --format='value(serviceAccountEmail)' | sed 's|.*/||')" \
  --role=roles/secretmanager.secretAccessor
```

(The very first submit may fail with "repository not found" if the Artifact Registry
repo doesn't exist yet — either run step 2 first and re-submit, or pre-create it:
`gcloud artifacts repositories create prereasoner --repository-format=docker
--location=us-central1`.)

The context builder requires a clean Git `HEAD`, archives only reviewed serving files, verifies every
weight against `engine/data/weights_manifest.json`, and writes the source commit into the image context.
Do not replace it with a direct working-tree upload.

### 2. Terraform apply

**State comes first.** The checked-in GCS backend is partial and has no bucket or prefix. Supply a
versioned, access-restricted backend at `terraform init`; the Community deployer does this
automatically. Never run `apply` against an existing project from an empty state:
restore the production backend and import existing resources first. Otherwise Terraform will
propose duplicate Cloud Run, Cloud SQL, secret, IAM, and repository resources.

```bash
cd infra
terraform init -reconfigure \
  -backend-config="bucket=<PRIVATE_VERSIONED_STATE_BUCKET>" \
  -backend-config="prefix=<DEPLOYMENT_PREFIX>"
terraform apply -var project_id=<PROJECT> \
  -var image=<region>-docker.pkg.dev/<project>/<repo>/engine@sha256:<digest> \
  -var rtdb_url=https://<project>-default-rtdb.firebaseio.com \
  -var rtdb_trace_retention_days=7 \
  -var conversation_retention_days=90 \
  -var deterministic_execution_mode=auto \
  -var deterministic_python_row_limit=10000
```

Outputs include `service_url`, `sql_connection_name`, `sql_public_ip`, `db_password_secret`,
and the serving-role secret. `chat_url` is null unless the optional orchestrator is enabled.
The daily retention job always removes expired PostgreSQL conversations; when `rtdb_url` is set, the
same job also removes expired RTDB traces.

The service will deploy but return errors on `/api/reason`/`/api/knowledge` until the
database is seeded (next step). `/api/healthz` reports readiness once the models are loaded;
`/api/dimension` also requires the caller's Firebase ID token.

### 3. Seed the world database (one-time, ~15–45 min)

The engine resolves nothing until `knowledgebase."words"`, `knowledgebase."types"`, the friendly world
tables and `public.settlement` are populated (`db/README.md` §2). Run the seed from
**Cloud Shell** (or any machine) via `cloud-sql-proxy`:

```bash
# in Cloud Shell, repo checked out:
curl -Lo cloud-sql-proxy https://storage.googleapis.com/cloud-sql-connectors/cloud-sql-proxy/v2.14.2/cloud-sql-proxy.linux.amd64
chmod +x cloud-sql-proxy
./cloud-sql-proxy "$(cd infra && terraform output -raw sql_connection_name)" &

export KB_PG_HOST=127.0.0.1 KB_PG_PORT=5432 KB_PG_DB=world KB_PG_USER=postgres
export KB_PG_PASSWORD="$(gcloud secrets versions access latest --secret=prereasoner-api-db-password)"

pip install -r db/sync/requirements.txt        # requests, psycopg2 and numpy; no model — fits Cloud Shell

python db/sync/sync_wikidata.py --reset --high-only   # schema (init.sql) + geo import
python db/sync/build_world.py
python db/sync/build_words.py --cities
python db/sync/sync_types.py
python db/sync/unify_words_qid.py                     # optional health check
```

Full sync variant (several hours) and per-type syncs: `db/README.md` §3.

*Alternative:* package the same commands as a Cloud Run job using the engine image
(it already contains every dependency) with `db/` baked in or fetched — not automated
here because the seed is a one-time, long-running, Wikidata-rate-limited task that is
easier to babysit interactively.

### 3a. Gemini and the chat orchestrator

Gemini is the only external model, and it is always on: there is no switch. Every apply enables the
Vertex AI API and grants the engine's service account `roles/aiplatform.user` (reference generation,
in this project: `gemini_model`, default `gemini-3.8-flash`; `gemini_location`, default `global`).
For the engine's own-data closed choices (the Gemini Developer API's Decisions endpoint), Terraform
enables the Generative Language and API Keys APIs, creates an API key restricted to the Generative
Language API (`google_apikeys_key.gemini`), stores it in the `${service_name}-gemini-api-key` secret,
grants the engine's service account access to that secret, and injects it into the engine alone as
`GOOGLE_API_KEY`. No key is collected from the operator, and none reaches the chat service.

Terraform can also create the chat service and its dedicated service account, which receives its
own `roles/aiplatform.user` grant and calls Gemini on Vertex AI with no API key or secret.

```bash
python deploy/gcp/build_context.py --target chat --output /tmp/prereasoner-chat-build
gcloud builds submit /tmp/prereasoner-chat-build \
  --config /tmp/prereasoner-chat-build/cloudbuild.orchestrator.yaml

# Resolve the pushed tag to an immutable digest, then use the same backend/state and
# engine variables as the core apply in step 2.
gcloud artifacts docker images describe \
  us-central1-docker.pkg.dev/<project>/prereasoner/chat:latest
terraform -chdir=infra apply \
  -var project_id=<PROJECT> \
  -var image=<engine-image@sha256:digest> \
  -var enable_orchestrator=true \
  -var chat_image=<chat-image@sha256:digest>
```

Publish an accurate `/privacy` page and complete the operator review in `PRIVACY.md` before exposing
the Hosting route. Do not add a generic popup or model-provider choice to the reference client.

The chat startup probe calls `/readyz`, which checks the Gemini configuration and imports
the real MCP server module. `/healthz` is liveness only and must not be used as the deployment
readiness gate.

Terraform also creates `${service_name}-dataset-attestation` and injects its current version into
both services. It authenticates conversation-derived dataset metadata at the engine boundary. Do
not create a separate value for either service; rotating the Terraform-owned secret rotates both
bindings together on the next service revision.

### 4. Deploy the web frontend (advanced/manual Terraform workflow)

`web/firebase.json` rewrites `/api/**` to the Cloud Run service
(`prereasoner-api`, `us-central1` — keep in sync with `service_name`/`region` vars):

```bash
cd web
firebase use <PROJECT>
firebase deploy --only hosting,database    # hosting + RTDB security rules
```

The supported guided installer does not ask the operator to run this step. It creates an ephemeral
Hosting release context from the same checked-in `web/` tree and submits the Hosting release from
Cloud Build after applying Terraform. This manual section is only for operators who deliberately
manage the raw Terraform workflow themselves.

### 5. Smoke test

```bash
URL=$(cd infra && terraform output -raw service_url)
curl "$URL/api/healthz"      # {"ok": true, ...} once models are loaded
curl -X POST "$URL/api/dimension" -H 'Content-Type: application/json' \
     -H "Authorization: Bearer $FIREBASE_ID_TOKEN" \
     -d '{"data": "Paris", "mode": "analyze"}'
# /api/reason, /api/knowledge, and /api/dimension need a Firebase ID token.
```

## 6. Least-privilege serving + enrichment activation

The engine always serves as a dedicated **non-superuser** role (`serving` by default). There is
no Terraform option that gives the internet-facing service the `postgres` administration
credential. Cloud SQL initially adds built-in database users to `cloudsqlsuperuser`; the SQL bootstrap
removes that membership and the role-level `CREATEDB`, `CREATEROLE`, `REPLICATION`, and `BYPASSRLS`
capabilities. Database-level `CREATE` on `world` remains because the runtime creates isolated
conversation schemas. Reference enrichment remains off by default in raw Terraform; the guided
Community deployment explicitly enables the reviewed `iana_country` dataset.

- `serving_db_role` — name of the mandatory non-superuser Cloud SQL role.
- `admin_emails` - explicit Firebase email allowlist for `/api/admin/*`. Empty (the default)
  disables admin API access; forks never inherit a maintainer identity.
- `gemini_model`, `gemini_location` - the Vertex AI Gemini model and location both services use.
  Gemini itself has no on/off variable.
- `enrichment_active_datasets` — the deployment **allowlist** (2nd activation key; the 1st is
  per-dataset code approval in `engine/enrichment/registry.py`). Empty = enrichment off.

> CI and the release review run `terraform fmt -check` and `terraform validate` against the
> checked-in lock file. Run `terraform plan` against the correct restored state before every
> apply; validation alone cannot detect missing imports or verify live grants.
>
> Upgrade note: Gemini on Vertex AI replaced Anthropic. `anthropic_secret_id`, `anthropic_model`,
> and `chat_llm_provider` no longer exist; remove them from saved variable files. The next plan
> removes both Anthropic secret bindings and the `ANTHROPIC_*` / `LLM_PROVIDER` environment, and
> adds the Vertex AI grants. The out-of-band Anthropic secret itself was never Terraform-managed:
> delete it with `gcloud secrets delete` once the new revision serves.
>
> Upgrade note: Gemini no longer has an on/off variable or environment switch; remove the old
> external-model variable from saved variable files. The next plan drops the switch's environment
> entry from both services, keeps an existing engine Vertex AI grant (a `moved` block re-addresses
> it) or creates it, enables the Generative Language and API Keys APIs, and adds the engine's
> Gemini API key, its `${service_name}-gemini-api-key` secret, the engine's accessor grant, and
> `GOOGLE_API_KEY` on the engine.
>
> Upgrade note: `admin_emails` now reaches the service as an explicit `ADMIN_EMAILS` env var, and
> `engine/admin.py` no longer carries a hardcoded owner fallback. An existing deployment that used
> that fallback must pass `-var admin_emails=<owner@example.com>` or lose `/api/admin/*` (it fails
> closed with 403). This bites on an image-only redeploy too, not just on `terraform apply`.
>
> Upgrade note: the ECB refresh resources are now prefixed with `service_name`, so one apply
> REPLACES the `ecb-rates-refresh` Cloud Run job and the `ecb-rates-refresh-daily` scheduler.
> Schedule it away from the 16:30 UTC trigger, and re-check the job afterwards — a failed create
> leaves the deployment with no rates refresh at all.
>
> Both services' service-level `scaling {}` blocks are managed: they hold the warm instances. After any
> `gcloud run services update-traffic` (tags, pins) the Cloud Run API writes the block back on a service; applying a
> plan that shows only it creates no revision.
>
> Releases deploy revisions with gcloud: the hosted deployment releases an image with
> `gcloud run deploy --no-traffic --tag <tag>`, checks the tagged URL, asks it in the browser (below), moves traffic with
> `infra/shift_traffic.sh <service> <revision>`, and moves the jobs with `gcloud run jobs update
> --image`. gcloud names each revision, stamps the `client` it was made with, and adds tags; the
> services and jobs ignore those fields (`lifecycle.ignore_changes`), and the engine ignores its
> traffic, so a plan neither renames a revision nor drops a release's tag. Pass the
> released digests as `image` and `chat_image`, and the plan shows the services and jobs unchanged.
>
> A candidate engine is asked in the browser over the saved demo chats before its traffic moves. A trial chat revision is
> deployed with no traffic, its `ENGINE_BASE_URL` the candidate's tagged URL and its `CORS_ORIGINS` the site's own address, and
> the site's page, signed in, sends its `/chat` calls to that revision's tagged URL. The trial never takes traffic: the chat
> image is deployed once more with its own settings (`ENGINE_BASE_URL` the engine service's URL, no `CORS_ORIGINS`), and
> that revision and the engine's move together. On 2026-12-30 a fault the keep gate cannot see was found only after the shift,
> 17 minutes into serving it.
>
> Each service runs exactly one deployed revision. `infra/shift_traffic.sh` is the only way traffic
> moves, for a release and for a rollback: it routes 100% to the named revision and removes every tag
> on an older revision, and on one that served until this step, in the same command, then fails if any other revision is
> still routed or such a one tagged. A newer tagged revision that served nothing is a release candidate at its gate and keeps
> its tag. A rollback names both services, the engine's revision and the chat's released with it: on 2026-12-30 the chat of a
> build taken back served 17 minutes beside the older engine. Never move traffic with a bare `update-traffic`. The engine's two warm instances and
> the chat's one are a service-level minimum (`gcloud run services update --min`), divided among the revisions
> taking traffic; every revision's own minimum is 0. Never deploy with `--min-instances`: a revision-level
> minimum stays with a tagged revision whether or not it takes traffic, two 8 vCPU / 16 GiB engines
> with CPU always allocated. Until 2026-12-02 the minimum was per revision. Fifteen release tags left in place from 2026-11-21 to 2026-11-27 kept up
> to 26 idle engine instances running (about 2,000 instance-hours) and filled the database's 50
> connection slots, which failed the release smoke of 5ada49a1; the tag `years` left on 2026-12-01
> doubled the engine's cost again. A rollback names the previous revision; it starts cold.
> Cloud Run refuses a template change under an existing revision's name, so on a gcloud-released
> service a template change (environment, secrets, limits) is made with gcloud as well, and its
> plan must show no change afterwards.
>
> Upgrade note: the hosted deployment created `${service_name}-gemini-api-key` by hand on
> 2026-11-20 (version 1 holds a Gemini API key from outside this project) and released the engine
> with it before Terraform applied. Import the secret and the engine's accessor grant before the
> next apply; the build's account reads it through the `gcloud secrets add-iam-policy-binding`
> above, which Terraform does not manage:
>
> ```bash
> terraform import google_secret_manager_secret.gemini_api_key \
>   projects/<PROJECT>/secrets/prereasoner-api-gemini-api-key
> terraform import google_secret_manager_secret_iam_member.run_gemini_api_key \
>   "projects/<PROJECT>/secrets/prereasoner-api-gemini-api-key roles/secretmanager.secretAccessor serviceAccount:prereasoner-api-run@<PROJECT>.iam.gserviceaccount.com"
> ```

### 6a. Bootstrap the serving role

Serving is **not** read-only — it creates per-conversation and per-user `m_<hash>` master
schemas at request time (`engine/pg.py`, `engine/master.py`). So the role needs `CREATE` on the
database plus `SELECT` on the curated world data, and only **SELECT-only** on enrichment sources.
Apply in three steps to avoid a broken window (the role must be grantable *before* Cloud Run
points at it):

```bash
cd infra
# 1. Create the role + its secret WITHOUT repointing Cloud Run yet (-target skips the service).
terraform apply -var project_id=<PROJECT> -var image=<engine-image@sha256:digest> -var serving_db_role=serving \
  -target=google_sql_user.serving \
  -target=google_secret_manager_secret_version.serving_db_password

# 2. Run application migrations and bootstrap grants as the privileged postgres role (via
#    cloud-sql-proxy, as in step 3 above). The migration owns shared chat DDL; the legacy
#    lazy-fill definer functions remain only because migration checksums are immutable.
#    The grants step removes cluster-level role capabilities, gives serving chat DML, REVOKES any
#    legacy EXECUTE on those functions
#    (db.reference_grants.apply_shared_read_boundary), and audits that serving keeps zero
#    write paths into knowledgebase — shared facts are written by offline sync only.
SYNC_PG_USER=postgres SYNC_PG_PASSWORD=... python -m db.sync.app_migrations
#    Seed the world-table maintenance catalog and backfill last_refreshed_at from the evidence
#    that already exists (each active <source>.release row, else the newest per-row updated_at).
#    --backfill is safe to repeat: it never overwrites an observed refresh.
SYNC_PG_USER=postgres SYNC_PG_PASSWORD=... python -m db.sync.schedule --backfill --show
SYNC_PG_USER=postgres SYNC_PG_PASSWORD=... python -m db.reference_grants --role serving

#    The base world grants are still applied directly; verify the schema list against your
#    seeded DB (db/README.md) before running.
psql "$PROXY_CONN" <<'SQL'
  GRANT CONNECT, CREATE ON DATABASE world TO serving;      -- runtime conversation/master schemas
  GRANT USAGE ON SCHEMA knowledgebase, public TO serving;  -- curated world + public.settlement
  GRANT SELECT ON ALL TABLES IN SCHEMA knowledgebase, public TO serving;
  ALTER DEFAULT PRIVILEGES IN SCHEMA knowledgebase GRANT SELECT ON TABLES TO serving;
SQL

# 3. Now repoint Cloud Run at the (grant-ready) role.
terraform apply -var project_id=<PROJECT> -var image=<engine-image@sha256:digest> -var serving_db_role=serving
```

The privileged `postgres` credential stays reserved for sync/migration/grants jobs (via
`SYNC_PG_*`, see `.env.example` and `db/sync/_conn.py); serving never receives it.

### 6b. Activate a reference dataset

Per-dataset, after 6a:

```bash
# Grant chat DML plus SELECT-only on the dataset's source tables + audit privileges.
SYNC_PG_USER=postgres SYNC_PG_PASSWORD=... python -m db.reference_grants \
  --role serving --datasets iana_country

# Add it to the deployment allowlist and redeploy.
cd infra && terraform apply -var project_id=<PROJECT> -var image=<engine-image@sha256:digest> -var serving_db_role=serving \
  -var enrichment_active_datasets=iana_country
```

### 6c. Rollback

- **Disable enrichment only** (fast, keeps the role): re-apply with
  `-var enrichment_active_datasets=""`. Answers revert to own-data + world immediately.
- There is no superuser-serving rollback. Roll back to the previous image while retaining the
  least-privilege role and grants.

## Teardown

```bash
cd infra && terraform destroy -var project_id=<PROJECT> -var image=<engine-image@sha256:digest> [-var rtdb_url=...]
```

Notes:
- `deletion_protection` defaults to `true` on Cloud SQL and Cloud Run. An intentional teardown
  requires first applying `-var deletion_protection=false`, reviewing that plan, and then
  running destroy.
- Cloud SQL reserves a deleted instance's **name for about a week** — re-applying
  immediately needs `-var sql_instance_name=<new-name>`.
- Enabled APIs stay enabled (`disable_on_destroy = false`).
- Firebase Hosting/Auth/RTDB are not Terraform-managed: disable them in the Firebase
  console if desired.

## Cost estimate (us-central1, list prices, rough)

| Component | Config | Est. monthly |
|---|---|---|
| Cloud SQL | `db-g1-small` (Enterprise, shared core), regional HA, 20 GB SSD | Dominant fixed cost; regional HA is roughly twice the equivalent zonal instance. Verify current pricing before apply |
| Cloud SQL (Community install) | `db-custom-2-7680` (Enterprise, 2 vCPU / 7.5 GB), zonal | Pinned by `deploy/gcp/deploy.sh`, not by the default above. Bought for the seed restore: the HNSW rebuild over ~957 MB of vectors takes 31 min on a shared core and 3.5 min with a 2 GB in-memory build |
| Cloud Run | 16 Gi / 8 vCPU (second generation), up to 4 instances; min 0 in Community (scale to zero) | Usage based; verify the current regional price before apply |
| Cloud Run (chat) | 1 Gi / 1 vCPU, up to 3 instances; one kept warm where the engine keeps any, none in Community | About $53 for the warm one, CPU always allocated |
| Artifact Registry | ~3–4 GB image | ~$0.40 |
| Secret Manager | 1 secret, few accesses | < $0.10 |
| Cloud Build | E2_HIGHCPU_8, ~20 min/build | ~$0.30 per build |
| Firebase Hosting/Auth/RTDB | demo traffic | $0 within free quotas (Blaze plan required for the rewrite, but usage-billed) |
| **Total** | | Database cost above plus usage-based Cloud Run, build, registry, Firebase, and secret charges |

Cloud SQL dominates; provider prices change, so use the Google Cloud pricing calculator for
the selected region and tier before launch. To pause spend between demo sessions:
`gcloud sql instances patch prereasoner-world --activation-policy=NEVER`
(and `--activation-policy=ALWAYS` to resume) — storage (~$3.40/mo) still bills.
`db-f1-micro` (~$9/mo shared-core) technically works for the minimal seed but is slow
for HNSW builds and disallowed for some pgvector workloads' memory spikes; `db_tier`
is a variable — downsize at your own risk.
State `db_edition` rather than relying on the API: an omitted edition resolves to
`ENTERPRISE_PLUS`, which rejects every shared-core tier and so forces
`db-perf-optimized-N-2` — roughly 20x this line item, and a tier whose regional capacity
shortages fail `terraform apply` outright.
