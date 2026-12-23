# Database Bootstrap

> **Current naming debt:** the running code still stores Wikidata staging in PostgreSQL
> `public` and Wikidata serving projections in `knowledgebase`. These are legacy names, not
> the target open-source contract. New enrichment work must follow
> [`docs/KNOWLEDGE_ENRICHMENT_ROADMAP.md`](../docs/KNOWLEDGE_ENRICHMENT_ROADMAP.md):
> `wikidata` for Wikidata-owned data and publisher schemas listed in
> [`docs/SOURCE_DATA.md`](../docs/SOURCE_DATA.md) for new
> synchronized references. Domain meaning belongs in registry metadata, not duplicate
> `geo`/`finance` schemas, and `public` contains no application tables. Until the coordinated
> migration lands, the remainder of this file documents the
> schema names the current executable actually uses.

Everything needed to bootstrap the Postgres database (`world`) the engine serves
against, on a **fresh instance** — local Docker or Cloud SQL.

The database holds source, application, and tenant schema families:

| Schema | Contents | Created and filled by |
|---|---|---|
| `public` | raw Wikidata geo/type import (`settlement`, `country`, `admin`, `continent`, `currency`, `element`, `timezone`, `entity_label`) | `init.sql`, then `sync/sync_wikidata.py` |
| `knowledgebase` | Resolution index, taxonomy, friendly world tables/views, and QID-keyed faithful Wikidata tables named by exact type label | `init.sql` plus offline Wikidata sync/projection scripts |
| `iana` | Pinned IANA country codes, canonical zones, aliases, representative locations, and country-zone mappings | `python -m db.sync.sources.iana.sync` |
| `cldr` | Pinned CLDR territory/currency code data, localized names/symbols, temporal currency usage, and unit metadata | `python -m db.sync.sources.cldr.sync` |
| `google_libphonenumber` | Numbering-region patterns and formatting metadata | `python -m db.sync.sources.google_libphonenumber.sync` |
| `geonames` | Worldwide postal rows and the scoped `cities5000` place extract | `python -m db.sync.sources.geonames.sync` |
| `ecb` | Historical EUR reference exchange rates | `python -m db.sync.sources.ecb.sync` |
| `ec_tedb` | Dated EU VAT responses with category and CN/CPA codes | `python -m db.sync.sources.ec_tedb.sync` |
| `nager_date` | Bounded community public-holiday snapshots | `python -m db.sync.sources.nager_date.sync` |
| `cdc` | Effective CDC/NCHS ICD-10-CM tabular hierarchy | `python -m db.sync.sources.cdc.sync` |
| `nlm_cde` | Public NIH/NLM CDEs, forms, assessment structure, and rights flags | `python -m db.sync.sources.nlm_cde.sync` |
| `chat` | Conversation metadata, verified ownership, working-table manifests, named analyses, and immutable workbook revisions | `init.sql`, application migrations, and `engine/conversations.py` |
| `c_<32hex>` | One authorized conversation's uploads, selected private-reference copies, and world bridges | engine request path |
| `m_<md5(sub)>` | One verified user's persistent private reference dimensions | `engine/master.py` |

Connection config is env-var only (no hardcoded hosts). Serving uses `KB_PG_*`. Sync,
migration, release, and grant commands prefer `SYNC_PG_*` and fall back to `KB_PG_*` for
local development. In production the engine must use a non-superuser role; privileged sync
credentials belong only on offline jobs. See `sync/_conn.py`. The engine role still needs
the narrowly scoped database/schema privileges required to create conversation and private-reference schemas.

**Extensions required: `vector` (pgvector) and `pg_trgm`.** Nothing else — geo
"NEARBY" queries compute haversine distance in plain SQL over `settlement.lat/lng`,
so **PostGIS is NOT needed**.

## 1. Bootstrap a fresh Postgres

### a) Local Docker

The stock [`pgvector/pgvector`](https://hub.docker.com/r/pgvector/pgvector) image has
everything (`pg_trgm` ships in contrib):

```bash
docker run -d --name prereasoner-pg \
  -e POSTGRES_PASSWORD=devpassword -e POSTGRES_DB=world \
  -p 5432:5432 -v prereasoner-pg:/var/lib/postgresql/data \
  pgvector/pgvector:pg16

# apply the schema (idempotent)
docker exec -i prereasoner-pg psql -U postgres -d world < db/init.sql

export KB_PG_HOST=localhost KB_PG_PORT=5432 KB_PG_DB=world \
       KB_PG_USER=postgres KB_PG_PASSWORD=devpassword
```

### b) Cloud SQL (GCP)

Cloud SQL for PostgreSQL supports both extensions (`vector` since PG 15+ images,
`pg_trgm` always; PostGIS is also available but unused):

```bash
gcloud sql instances create prereasoner-world \
  --database-version=POSTGRES_16 --tier=db-custom-2-8192 \
  --region=us-central1 --storage-size=20GB --storage-auto-increase
gcloud sql users set-password postgres --instance=prereasoner-world --password="$PW"
gcloud sql databases create world --instance=prereasoner-world

# connect (public IP + SSL, or Cloud SQL Auth Proxy) and apply the schema
psql "host=<INSTANCE_IP> dbname=world user=postgres sslmode=require" -f db/init.sql

export KB_PG_HOST=<INSTANCE_IP> KB_PG_SSLMODE=require KB_PG_PASSWORD="$PW"
# On Cloud Run, use the unix socket instead: KB_PG_HOST=/cloudsql/<PROJECT>:<REGION>:prereasoner-world
```

`CREATE EXTENSION vector / pg_trgm` in `init.sql` works as the `postgres` user on
Cloud SQL (it is granted `cloudsqlsuperuser`).

## 2. What a fresh deployment creates vs what must be pre-synced

**Created by the serving engine:**

- conversation schemas, upload/selected-reference tables, and bridge tables — created on first use and replaced
  only when their content hash changes;
- per-user master schemas and tables — created when authenticated users save references.

Serving is deliberately read-only and network-free for shared facts. It never creates a
Wikidata table, fetches a missing entity, or appends to `knowledgebase."words"`. A value that
is not present in the synchronized indexes is unresolved and the request abstains or clarifies.

**Must be pre-synced (the engine cannot answer without them):**

- `knowledgebase."words"` — the pgvector resolution index. *Every* entity resolution
  ("cities in US", value-membership column routing, the cell bridge) does an exact
  `norm` match and/or an HNSW `<=>` search here. Empty index ⇒ nothing resolves,
  and world grounding is gated on the words index.
- `knowledgebase."types"` — the taxonomy and resolver-type mapping used by world grounding.
- `public.settlement` (with lat/lng) — the geo NEARBY primitive
  ("big cities near Paris") reads it directly.
- `knowledgebase."Cities"/"Countries"/...` — the planner's friendly world tables/views.

## 3. Sync workflow

Install script deps first: `pip install -r db/sync/requirements.txt`.

### Minimal seed (enough for the demo questions; ~15–45 min, mostly WDQS)

```bash
psql ... -f db/init.sql                              # schema (idempotent)
python db/sync/sync_wikidata.py --reset --high-only  # countries/currencies/elements + cities pop>=100k
python db/sync/build_world.py                        # friendly world tables from public.*
python db/sync/build_words.py --cities               # the pgvector words index (+HNSW)
python db/sync/sync_types.py                         # taxonomy -> knowledgebase."types" + type words
python -m db.sync.build_qid_world                     # offline city/country serving projections
python -m db.sync.build_u_s_state                    # offline state projection
python db/sync/unify_words_qid.py                    # verify the qid walk (optional health check)
```

That makes the demo paths work: entity resolution ("US"→United States), world joins
(city→country→continent), aggregates, geo NEARBY (for cities ≥100k), and any qid-keyed
entity tables that were included in the offline sync.

### Full sync (complete settlement long tail + aliases; several hours of WDQS)

```bash
python db/sync/sync_wikidata.py --reset              # settlements down to pop>=1000 (~174k rows)
python db/sync/build_world.py
python db/sync/build_words.py --cities --city-aliases   # ~213k word rows incl. Wikidata aliases ("Bombay"->Mumbai)
python db/sync/sync_types.py
python -m db.sync.build_qid_world
python -m db.sync.build_u_s_state
python db/sync/mirror_schema.py                      # optional: discover/pre-create long-tail type tables
python db/sync/build_wikipedia.py                    # optional: pre-create empty qid-PK entity tables
```

Both syncs place each settlement in its region (`settlement.region_qid`: the first-level subdivision its
administrative entity is or lies in), which `build_qid_world` projects as the city's located-in entity, the key that
tells Springfield, Massachusetts from Springfield, Missouri. `python -m db.sync.sync_wikidata --regions` refreshes only
that (~45 minutes of WDQS; it holds no lock or connection while it reads), then rebuild the projection.

`import_dump.py` is a legacy alternative bulk import from the
`philippesaade/wikidata` HF parquet dump (resumable, `CHUNK_DIR` env controls the
chunk cache dir). The importer pins an immutable dataset revision; the WDQS path above has
better city coverage.

### Per-type / single-entity sync (offline maintenance only)

```bash
python db/sync/sync_entity.py --qid Q6256 --label country --max 1000   # bulk one type
python db/sync/sync_entity.py --qid Q515 --label city --lazy "Kyoto"   # one entity for a maintainer
python -m db.sync.sync_counties --apply                                  # every US county into "administrative territorial entity"
python -m db.sync.sync_states --apply                                    # each covered country's divisions the states table lacks
```

These commands are sync/maintenance tools. They are never imported by the serving request
path. After a per-type sync, rebuild `words` and any qid projections that depend on it before
serving the new snapshot. A bulk `sync_entity` run of the administrative territorial entity type
writes its own sample of the class again: run `sync_counties --apply` after it.

`sync_states` reads Wikidata's present divisions of each country `public.admin` already holds
divisions of, and adds the ones the table lacks to `public.admin`, `knowledgebase."States"`,
`knowledgebase."u_s_state"` and `knowledgebase."words"` (one word each, the division's name) in one
transaction; without `--apply` it prints what it would add and writes nothing. Serving matches cells
against the word bundle (`engine/data/kb_words/`), so a division it adds is read only after the bundle
is built on the new words and promoted (`training/kb_tables`: `export`, `vectors grow`, `vectors
assemble`, `calibrate`, `promote`).

### Source-owned reference sync

These synchronizers create their schema and tables only when invoked. They download a
pinned release, validate the complete declared input, insert an immutable content-addressed
release, verify table counts, and activate it in one transaction:

```bash
python -m db.sync.sources.iana.sync --dry-run
python -m db.sync.sources.iana.sync

python -m db.sync.sources.cldr.sync --dry-run
python -m db.sync.sources.cldr.sync
python -m db.sync.sources.google_libphonenumber.sync
python -m db.sync.sources.geonames.sync
python -m db.sync.sources.ecb.sync
python -m db.sync.build_exchange_rate       # project the active ECB release into knowledgebase.exchange_rate
python -m db.sync.sources.ec_tedb.sync --situation-on 2026-08-17
python -m db.sync.sources.nager_date.sync --year-start 2025 --year-end 2027
python -m db.sync.sources.cdc.sync
python -m db.sync.sources.nlm_cde.sync --version 2026-08-17

# Upgrade source schemas that already exist; no source download is performed.
python -m db.sync.migrations

# Apply application-schema migrations as the privileged admin, before serving flips roles.
python -m db.sync.app_migrations

# Remove Cloud SQL's inherited administrator membership and role-level capabilities, grant chat DML,
# and add read-only access only for activated reference datasets.
python -m db.reference_grants --role prereasoner_runtime

# Atomically reactivate a previously validated immutable release.
python -m db.sync.releases --schema iana --release-id <retired-release-id>
```

Use `--archive <path>` to validate and load an already-downloaded release. Rerunning the
same active content is idempotent. The IANA sync fully materializes `iso3166.tab`,
`zone1970.tab`, and default-release `Zone`/`Link` records into 5 data tables; it deliberately
does not claim compiled timezone transitions. The CLDR sync fully materializes its declared
territory, currency, unit, and localized territory/currency display structures into 14 data
tables across every locale file; it does not mirror unrelated CLDR calendars, collation,
annotations, or numbering data.

The ECB synchronizer owns the immutable source history in `ecb.exchange_rate`; the projection
builder is a separate idempotent step because `knowledgebase."exchange_rate"` is also created
by `db/init.sql`. It adds or upgrades `rate_to_<currency>` columns to exact `NUMERIC(58,20)`
before each rebuild, so a fresh bootstrap and a rerun use the same migration-safe path without
introducing binary-float error into currency calculations.

Source schema migrations are checksummed in each source's `schema_migration` table and run
independently of source downloads. The runner skips absent source schemas, takes a
transaction-scoped advisory lock, and rolls back a source migration on failure. A
synchronizer refuses to reuse an active release whose materialized schema version is older
than the version required by its checked-in source contract.

See [`docs/SOURCE_DATA.md`](../docs/SOURCE_DATA.md) for exact table counts, source scope,
licenses, quality limits, and the credential-gated WHO/LOINC commands. Run
`python -m tests.test_source_sync` for the hermetic parser/validation suite. These tables
are materialized foundations and do not become planner-visible merely because their physical
release is active. `iana_country` is code-approved. Raw Terraform selects it only when the serving
deployment explicitly sets `ENRICHMENT_ACTIVE_DATASETS=iana_country`; the guided Community deployment
sets it after applying the matching grants. The raw Terraform default is empty.

## 4. Storage expectations (rough)

| State | Estimate |
|---|---|
| minimal seed (`--high-only`, words `--cities`) | ~10k settlements, ~40–60k word rows ⇒ **well under 1 GB** incl. HNSW |
| full sync | ~174k settlements, ~213k word rows (384-dim vectors ≈ 1.5 KB each) ⇒ words table + HNSW index ≈ 1 GB; **~2–3 GB total** |
| nine active publisher-source schemas (2026-08-17) | about **985 MB** total: GeoNames 650 MB, NLM CDE 175 MB, ECB 75 MB, CLDR 61 MB, and smaller sources |
| serving growth | conversation bridges and private reference schemas grow with use; shared reference tables change only during an offline release |

The verified Cloud SQL database was 3,229 MB after these imports. A 20 GB disk remains
comfortable for the active set, but a future full Open Food Facts or GLEIF import requires a
separate measured storage budget.
