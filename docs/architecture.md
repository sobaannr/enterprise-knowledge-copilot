# Architecture

Gemini API + FastAPI + LangGraph + SQLAlchemy/Alembic (SQLite or PostgreSQL) + local FAISS/BM25. No model weights are downloaded.

```mermaid
flowchart TD
  UI[Browser / scoped MCP client] --> Auth[Authenticate: user token or shared role token]
  Auth --> Resolve[Resolve one incident: ID, category, 'last week', memory; refuse ambiguity]
  Resolve --> Decompose[Bounded subqueries from the incident's own title]
  Decompose --> Filter[Tenant / role / metadata / quarantine filtering]
  Filter --> Rewrite[Gemini query rewrite, optional]
  Rewrite --> Search[BM25 + cached Gemini embeddings / FAISS, reciprocal rank fusion]
  Search --> Rank[Gemini rerank of allowed IDs, optional]
  Rank --> Parent[Expand matched children to parent context]
  Parent --> SQL[Join incident, impact, customer and subscription records]
  Parent --> Sources[Up to 4 unlinked passages as 'retrieved' sources]
  SQL --> Generate[One Gemini call: cited claims + per-customer ticket notes]
  Sources --> Generate
  Generate --> Verify[Separate Gemini support check of claims and notes]
  Verify --> Notes[Verified note, or template fallback per customer]
  Notes --> Save[Persist exact proposal, payload digest, evidence digest, expiry]
  Save --> Human[Operator review, optional note edits]
  Human --> Fresh[Recheck role, digest, expiry and evidence]
  Fresh --> Commit[Atomic tickets + audit transaction]
```

## Who decides what

| Decided by code and data | Written by Gemini | Decided by a person |
|---|---|---|
| Tenant and role (from the credential), which incident, which customers are eligible (impact certainty, enterprise tier, active subscription), assignee, approved procedure, ticket sources, conflicts such as superseded guidance or a policy contradiction | Query rewrite, rerank order, the cited answer, each eligible ticket's note | Approve or reject; optionally edit notes |

The model cannot select another tenant, invent recipients, run SQL, call tools, or approve anything. Generation uses structured output only; there is no function calling.

## Generalisation

Incidents carry a `category` (`authentication`, `billing`, `data`) and links to a report, an optional workaround (with an approval flag) and a policy. Impacts carry certainty and a free-text `impact_summary`; documents may be `superseded_by` another. The workflow is generic over these fields:

- **Resolution:** an explicit ID or selector wins, then conversation memory, then category keywords, then "last week". When several incidents match, the run stops and lists them.
- **Conflicts:** a linked document whose guidance is superseded produces `superseded_guidance`. The seeded authentication policy contradiction is a data-driven rule, not general contradiction detection.
- **Gaps:** suspected-only impact, unapproved workarounds and missing owners are reported, not guessed.

New incidents are created and linked with the CLI (`copilot incident`, `copilot supersede`). No code changes are needed.

## Verification

Claims must cite known source IDs. The support check (`judge`) gets the claims and the screened notes in one call. Missing, duplicate or incomplete verdicts fail closed:

- A rejected answer claim means no actionable proposal.
- A rejected or invalid note reverts that ticket to the template note. `verification.notes_fallback` records the reason: `missing`, `duplicate`, `cited_outside_customer_evidence`, `blocked_pattern` or `not_supported_by_cited_sources`.

A note may cite only that customer's sources: `record:<customer>`, its impact evidence, the report, workaround and policy. A second model call is evidence of support, not proof of truth.

## Retrieval

- **Chunks and keys:** children of 180 words with 35-word overlap map into parents of up to 600 words. Chunking and the injection scan are memoised by content hash. One BM25 index is built per request.
- **Embeddings:** stored in SQL as float32 blobs, keyed by tenant, model, dimensions, task and text hash. Cache lookups are batched (500 keys per query).
- **FAISS indexes:** an LRU of up to 8 indexes keyed by the authorised chunk signature, so repeat searches over the same visible corpus skip rebuilding. Permission changes alter the signature, and the index is never shared across different visible sets.
- **Rewrite and rerank** are optional stages. If they fail, retrieval continues without them and the run records `degraded_stages`. Embedding or generation failures still fail the run.

Retrieved passages from documents not linked to the incident are `authority: "retrieved"`. They can support the answer but never enter ticket evidence or the evidence digest.

## Resilience

- **Time budget:** each request has a budget (`COPILOT_RUN_TIMEOUT_SECONDS`, default 180) that bounds every provider timeout and retry.
- **Retries:** transient 5xx responses get up to two retries. For 429, Google's `RetryInfo` is honoured: short per-minute limits are waited out if the budget allows, while daily limits stop immediately and report when the quota resets.
- **Fallback models:** a model that is missing (404), keeps failing (5xx), times out or is out of quota triggers the next model in `GEMINI_FALLBACK_MODELS`. The failed model then cools down (at least 120 s, longer when Google gives a reset time), so later calls skip it.
- **Wire schemas:** the model is sent a structure-only JSON schema because length and count limits can make Gemini refuse the schema with a 400. The strict pydantic models enforce every limit locally.

## Persistence and migrations

Alembic owns the schema (`copilot/migrations`):

- `0001` is the original baseline.
- `0002` adds category, supersession, impact summaries, binary vectors with timestamps, users and indexes.

Startup runs `upgrade head`. A pre-Alembic database is stamped at `0001` and then upgraded in place. SQLite uses batch mode.

## Approval and duplicate prevention

Analysis persists a run and an exact proposal but creates no tickets. The operator submits the digest they reviewed. Note edits rewrite only the note text, recompute the payload digest and keep `reviewed_digest`, so a retry with either digest returns the same receipt. A compare-and-swap on status and digest serialises competing decisions. Ticket inserts and audit events commit together, and a `(tenant, incident, customer)` unique key prevents duplicates across proposals.

## Identity and operations

`copilot user add` issues a personal token (`wp_…`), shown once and stored as SHA-256; actors are recorded as `user:<name>`. Shared role tokens remain for local development and can be turned off with `COPILOT_SHARED_TOKENS=false`. `COPILOT_ENVIRONMENT=production` refuses the demo tokens and seed data. Every request gets an `X-Request-ID` and a JSON access log line. `copilot prune` applies retention. See [operations.md](operations.md).

Tickets are local records. External delivery (Jira, CRM) would need a transactional outbox, remote idempotency keys and reconciliation. In-flight analyses are not checkpointed; rerun them.
