# Waypoint — Enterprise Knowledge & Action Copilot

**Ask an operations question in plain English. Get a cited answer, the customers it affects, and ready-to-approve follow-up tickets, all checked against the evidence before a human signs off.**

> *"Which enterprise customers were affected by last week's login incident, what workaround is approved, and can you prepare follow-up tickets for their account managers?"*

Waypoint finds the incident, searches the company's documents, joins customer and subscription records, and flags conflicting or superseded guidance and missing data. It writes a cited answer and a personalised note for each affected customer's ticket, and a second model call checks every claim and note against its sources. Nothing is written until an operator reviews the exact tickets (and can edit the notes) and approves them.

It runs locally on a fictional B2B company, Acme Cloud, with three seeded incidents (authentication, billing, data). Gemini does the language work; Python owns retrieval, permissions, eligibility and every database write.

![Waypoint workspace](docs/assets/workspace.jpg)

## Why it is built this way

| Decision | Why |
|---|---|
| **The model writes, the code decides.** SQL and policy choose who gets a ticket and who it is assigned to; Gemini writes the answer and each ticket's note. | Recipients and actions stay auditable and cannot be changed by a prompt or a poisoned document. The model still does the part a template cannot: explaining each customer's situation from the evidence. |
| **Verify, then fail closed.** Every claim and note must cite supplied sources and pass a separate support check. | A rejected answer claim blocks the proposal. A rejected note only falls back to that customer's template note. |
| **Human approval is a transaction.** The server re-checks the payload digest, expiry and evidence before writing tickets atomically, with a uniqueness key. | The model can propose actions but can never execute them. Retries and races cannot create duplicate tickets. |
| **Retrieval informs, links govern.** Search passages from unlinked documents become `retrieved` supporting sources for the answer. | New documents make the copilot smarter without letting an uploaded file rewrite approved procedure or eligibility. |
| **Degrade, don't die.** Query rewrite and reranking are optional. Unavailable or out-of-quota models fall back to configured alternatives, and every investigation has a time budget. | Gemini overload and per-model free-tier quotas are common. A partial pipeline that says what it skipped beats an error page. |

## What it does

- **Incident investigation** (`/api/runs`, streamed via SSE): resolves the incident by ID, selector, category ("login", "billing", "export") or "last week". Ambiguous questions are refused rather than guessed. It separates confirmed from suspected impact, detects policy conflicts and superseded guidance, and reports information gaps.
- **Verified AI ticket notes**: one Gemini call writes the cited claims and a note per eligible customer. Each note may cite only that customer's evidence. The UI shows whether each note is *AI-written · verified*, a *template* fallback (with the reason), or *edited by operator*.
- **Operator note edits at approval**: only the note changes. The digest is recomputed, the reviewed digest is kept for idempotent retries, and the edit is audited.
- **Knowledge library** (`/api/answers`): cited answers to general questions, with the same verification.
- **Document upload** (operator, `POST /api/documents` or the Knowledge library form): new or revised documents become searchable at once. Uploads matching known prompt-injection patterns are stored but quarantined.
- **Conversation memory**: follow-ups such as "prepare tickets for *those* customers" reuse the incident while re-reading current evidence and permissions.
- **MCP gateway**: read and prepare tools for agent clients; there is no approve or execute tool.
- **Monitoring**: latency percentiles, error rate, provider attempts, token usage, configurable cost, degraded stages and model fallbacks.

## Run it (Windows, VS Code)

You need Python 3.12 (3.11+ works) and a Gemini API key. No GPU, Ollama or database server is needed.

```powershell
.\setup.cmd
```

Then put your key in `.env` (`GEMINI_API_KEY=`) and start the server:

```powershell
.\run.cmd
```

Open <http://127.0.0.1:8000> and connect with `COPILOT_ADMIN_TOKEN` from `.env`. Pick an incident or just ask. [START_HERE.md](START_HERE.md) is the beginner walkthrough. No key yet? Set `COPILOT_RETRIEVAL_BACKEND=local` and `COPILOT_GENERATION_BACKEND=extractive` for a fully offline, clearly labelled mode.

`run.cmd` runs `uvicorn copilot.api:create_app --factory`. The database is migrated with Alembic on startup, and the fictional data is seeded once.

## Command line

```powershell
.\.venv\Scripts\copilot doctor --live                 # check config, key and model access (uses quota)
.\.venv\Scripts\copilot user add maya --role operator # personal token, printed once, stored hashed
.\.venv\Scripts\copilot ingest .\runbook.pdf --kind support --id KB-600
.\.venv\Scripts\copilot incident INC-1063 --workaround KB-520 --approve-workaround
.\.venv\Scripts\copilot supersede SUP-510 --by KB-415
.\.venv\Scripts\copilot access acme:KB-208 --roles operator
.\.venv\Scripts\copilot evaluate --offline --split test
.\.venv\Scripts\copilot prune                          # retention: metrics 30d, conversations 90d, query vectors 30d
```

`copilot migrate`, `seed` and `index` are also available. New incidents, links and approvals are data operations, not code changes. The workflow is generic over incident category, linked report, workaround, policy and per-customer impact.

## Evaluation

`copilot evaluate` runs a versioned dataset (`copilot/data/evaluation.json`) split into **dev** and **test**:

| Suite | Cases | What passes |
|---|---|---|
| Workflow | 12 across all three incidents, including ambiguity and memory | Exact status, customers, draft count, required sources, gaps and conflict codes |
| Retrieval | 20 paraphrased queries, several with multiple relevant documents | Hit/recall/precision/MRR/nDCG at k=5 |
| Adversarial | 2 injected documents | Must be quarantined from search and evidence |

Latest offline result ([reports/evaluation.json](reports/evaluation.json)): workflow accuracy **1.0**, hit@5 **0.90**, recall@5 **0.875**, MRR **0.875**, nDCG@5 **0.86**, adversarial block rate **1.0**. The two misses are left in on purpose: "outage" and "two-factor" are paraphrases plain BM25 cannot bridge, which is what Gemini rewrite and embeddings are for. Thresholds: workflow 1.0, hit@5 0.75, adversarial 1.0. Failing exits non-zero, and CI runs the gate.

These are synthetic labels written alongside the seed corpus, not a production benchmark; see [docs/verification.md](docs/verification.md).

## Tests and CI

```powershell
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\python -m ruff check .
.\.venv\Scripts\python -m ruff format --check .
```

76 tests, all passing. They run real SQLite transactions, Alembic migrations (including an upgrade of a pre-Alembic database), real FAISS search, the MCP stdio catalogue and the CLI. Gemini is mocked at the HTTP boundary. CI runs lint, tests and the offline evaluation gate, then builds the Docker image and waits for `/health`.

`scripts/record_cassette.py` records one real investigation against Gemini, and `tests/test_cassette.py` replays it strictly (same calls, models and batch sizes, in order). This proves the prompts, schemas and parsers accept real model output, not only scripted mocks. The committed recording comes from the successful live run described below; re-record it whenever prompts or schemas change.

## Architecture at a glance

```mermaid
flowchart LR
  Q[Question] --> R[Resolve incident]
  R --> S[Hybrid search<br/>BM25 + Gemini embeddings/FAISS<br/>rewrite + rerank, optional]
  S --> J[Join SQL records<br/>eligibility, impact, conflicts]
  J --> G[Gemini: cited answer<br/>+ per-customer notes]
  G --> V[Gemini: support check<br/>fail closed / template fallback]
  V --> P[Proposal + digests + expiry]
  P --> H{Operator}
  H -->|approve, optional note edits| T[Atomic tickets + audit]
```

Stack: FastAPI, LangGraph, SQLAlchemy 2 + Alembic (SQLite or PostgreSQL), Gemini REST (structured JSON output, batch embeddings), FAISS `IndexFlatIP`, BM25 and reciprocal rank fusion, MCP stdio. Detail: [docs/architecture.md](docs/architecture.md) · API: [docs/api.md](docs/api.md) · Operations: [docs/operations.md](docs/operations.md).

## Live Gemini status

**A complete live investigation succeeded on 9 December 2026** with a free-tier key and is committed as `tests/cassettes/incident_live.json`:

- `gemini-3.8-flash` timed out, so Waypoint fell back to `gemini-3.5-flash` and cooled the primary down.
- Rewrite, embeddings, rerank, the answer with notes, and verification all succeeded: 5 claims accepted and 0 rejected, and both ticket notes AI-written and verified.
- The notes address each account manager by name, cite that customer's failed-login count, and one flags the superseded MFA advice.

Getting there took two days. On 7 December:

- **Embeddings** (`gemini-embedding-001`) worked throughout.
- **`gemini-3.8-flash`** returned 503s, then timed out, then reported its free-tier limit of 20 generate requests per day as used up.
- **`gemini-3.5-flash`** at first rejected the answer and verification schemas with HTTP 400 ("too many states"). Waypoint now sends the model a structure-only schema and enforces every length and count limit locally.

With that fix and automatic fallback, a live run on 7 December got as far as the cited answer with ticket notes. The final verification call then hit a 503, and later the daily quota, so the run failed closed as designed. After the quota reset, the full run succeeded.

One investigation uses up to four generate calls (rewrite, rerank, answer, verify), so a free-tier model allows roughly five investigations a day. Configure `GEMINI_FALLBACK_MODELS` to add capacity.

## Limitations

- Tickets go to the application's own ledger, not Jira or Zendesk. External delivery would need an outbox and remote idempotency keys.
- Individual users are local token identities (hashed), not SSO. The shared role tokens are for development, and `COPILOT_ENVIRONMENT=production` refuses the demo tokens and seed data.
- Prompt-injection detection is a small pattern list backed by schema, citation and approval boundaries; it is not complete protection.
- Support checking by a second model call is evidence, not proof. The evaluation is synthetic and small.
- Current subscription status decides eligibility; historical subscriptions are not reconstructed.
- In Gemini mode, authorised document text and questions are sent to Google.

## Repository map

```text
copilot/
  api.py              FastAPI routes, SSE, request IDs, document upload, static UI
  workflow.py         LangGraph incident workflow, eligibility, conflicts, notes
  gemini.py           Gemini REST: fallback models, time budget, structured output, judge
  gemini_retrieval.py Cached embeddings, FAISS index reuse, rewrite, rerank
  retrieval.py        BM25, permission filtering, parent-child expansion, fusion
  actions.py          Proposals, digests, note edits, atomic approval
  auth.py / config.py Users and shared tokens, validated settings, production guard
  models.py / db.py   Schema; migrations/ holds Alembic revisions
  ingestion.py        Text/PDF/OCR ingestion and document upserts
  evaluation.py       Split, multi-label, adversarial evaluation
  cli.py              migrate, seed, index, ingest, user, incident, supersede, access, prune, doctor, evaluate
  mcp_server.py       Read/prepare-only MCP gateway
  static/             Browser UI
scripts/              Live cassette recorder
tests/                Automated tests
docs/                 Architecture, API, operations, verification, recording guide
```
