# Operations

## Environments and identity

| Setting | Development default | Production |
|---|---|---|
| `COPILOT_ENVIRONMENT` | `development` | `production`: refuses the public demo tokens and `COPILOT_SEED_DEMO=true` at startup |
| `COPILOT_SHARED_TOKENS` | `true`: the two role tokens work | Set `false` once individual users exist |
| `COPILOT_ADMIN_TOKEN` / `COPILOT_READER_TOKEN` | Demo values (a warning is logged) | Long random values, or disable shared tokens |

Individual users:

```powershell
.\.venv\Scripts\copilot user add maya --role operator   # prints a wp_… token once; only its SHA-256 is stored
.\.venv\Scripts\copilot user list
.\.venv\Scripts\copilot user disable maya
```

Audit and monitoring record `user:maya` as the actor. Conversations and saved runs belong to that actor.

## Database migrations

Startup runs Alembic `upgrade head`; `copilot migrate` does the same by hand. An existing database created before Alembic is detected, stamped at the baseline (`0001`) and upgraded, so no records are lost. For PostgreSQL, run `copilot migrate` once before scaling to several API processes.

Adding a schema change means writing a migration with `alembic revision` against `copilot/migrations`. Do not rely on `create_all`.

## Gemini capacity

| Setting | Default | Notes |
|---|---|---|
| `GEMINI_GENERATION_MODEL` | `gemini-3.8-flash` | |
| `GEMINI_FALLBACK_MODELS` | `gemini-3.5-flash` | Comma-separated and tried in order. Free-tier quotas are per model, so each fallback adds capacity |
| `COPILOT_RUN_TIMEOUT_SECONDS` | 180 | Budget for one investigation, including retries and fallbacks |
| `COPILOT_GEMINI_REWRITE` / `COPILOT_GEMINI_RERANK` | `true` | Turn either off to save two generate calls per search; retrieval still works |

`copilot doctor --live` reports which model answered and any fallback taken. Monitoring shows fallbacks and degraded stages per operation.

## Logging and request IDs

Every HTTP request is logged as one JSON line (method, path, status, latency, actor, request ID) on the `copilot.request` logger. A valid `X-Request-ID` header (8–64 letters, digits, `.`, `-` or `_`) is echoed back; anything else is replaced with a fresh ID.

## Retention

```powershell
.\.venv\Scripts\copilot prune --metrics-days 30 --conversation-days 90 --query-embedding-days 30
```

This deletes:

- operation metrics older than the limit;
- conversations (with their turns) whose last activity is older than the limit;
- cached query embeddings older than the limit;
- document embeddings for text that no longer exists in any document.

Runs, proposals, tickets and audit events are kept, because they are the action record. Schedule `prune` daily with Task Scheduler or cron.

## Documents

- **Upload:** operators can upload text through the UI or `POST /api/documents`, or ingest files with `copilot ingest PATH --kind KIND [--id ID]`. Re-uploading an ID creates a new revision.
- **Quarantine:** text matching known injection patterns is stored but quarantined. It stays out of search and evidence.
- **Links and supersession:** `copilot incident` links documents to incidents and approves or unapproves workarounds. `copilot supersede OLD --by NEW` marks outdated guidance, and investigations then flag it as a conflict.
- **Access:** `copilot access DOC --roles ...` restricts who can read a document.

## Health and containers

`GET /health` checks database connectivity. The Docker image runs as a non-root user and serves `uvicorn copilot.api:create_app --factory`. CI builds the image and waits for `/health`. `compose.yaml` adds PostgreSQL with a persistent volume.

Before exposing the service, put TLS and rate limiting in front of it, back up the database, and use individual users.
