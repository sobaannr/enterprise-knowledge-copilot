# Verification record

## Automated (9 December 2026)

There are 76 tests on Python 3.12 / Windows: 75 pass, and 1 (the live-cassette replay) is skipped until a recording exists. `ruff check` and `ruff format --check` are clean. CI also builds the Docker image and probes `/health`.

| Area | What is exercised |
|---|---|
| AI path (mocked at HTTP) | Single answer+notes call; judge over claims and notes; note fallback reasons; retrieved passages reach the answer without entering ticket evidence; operator note edits re-digest and audit; idempotent retries |
| Approval | Exact digest, expiry, stale evidence, rejection, concurrent decisions, duplicate prevention |
| Generalisation | Billing incident (supersession conflict, non-enterprise exclusion), data incident (unapproved workaround gap), category resolution, ambiguity refusal |
| Retrieval | BM25 lexical index, reciprocal rank fusion, real FAISS with index reuse, degraded rewrite/rerank, batched cache lookups, permission filters, parent containment |
| Resilience | Fallback after 503, fallback after 429 quota, model cooldown, daily-quota no-retry with reset time, short rate-limit wait using RetryInfo, time budget, structure-only wire schemas |
| Platform | Alembic migrations match the models; upgrade of a pre-Alembic database; individual users; production refusal of demo tokens; document upload (body- and title-injection quarantine); request IDs; lazy app import; retention keeps active conversations |
| Security and memory | Injection queries and documents, quarantine, conversation ownership, back-reference parsing |
| Interfaces | CLI end to end, MCP stdio tool list, SSE ordering |

`tests/test_cassette.py` was itself checked by generating a temporary cassette from a scripted responder, including a fallback, replaying it, and deleting it.

## Offline evaluation

`copilot evaluate --offline` (schema v2, k=5, [reports/evaluation.json](../reports/evaluation.json)):

| Metric | All | Dev | Test |
|---|---|---|---|
| Workflow accuracy (12 cases) | 1.0 | 1.0 | 1.0 |
| Hit@5 (20 queries) | 0.90 | 0.875 | 0.917 |
| Recall@5 | 0.875 | 0.813 | 0.917 |
| MRR@5 | 0.875 | 0.875 | 0.875 |
| nDCG@5 | 0.859 | 0.827 | 0.881 |
| Adversarial block rate (2) | 1.0 | n/a | 1.0 |

Labels are synthetic and were written alongside the corpus. They are a regression gate, not a benchmark.

## Browser check

The UI was checked against a scratch SQLite database in offline mode:

- connecting with a token, and the actor and role display;
- incident selector with categories;
- streamed billing investigation, with the superseded-guidance conflict and source authority labels;
- approval with one edited note (the receipt and audit list `edited_customer_ids`);
- operator upload, both clean and quarantined;
- Monitoring and Activity panels.

## Live Gemini (7 December 2026, free-tier key)

| Call | Result |
|---|---|
| `gemini-embedding-001` batch embeddings | 200 OK, repeatedly |
| `gemini-3.8-flash` generate | 503 after retries, then 60 s timeouts, then 429 daily limit (20 requests per day per model) |
| `gemini-3.5-flash` answer and verification schemas | 400 "too many states", fixed by sending structure-only schemas |
| `gemini-3.5-flash` after the fix | Rewrite, rerank and the cited answer with ticket notes succeeded. The verification call then got 503, and later the daily limit |

Each failure led to a code change: fallback on 429 and timeouts, model cooldown, RetryInfo handling, and wire schemas. All are covered by tests. No complete live run end to end has been recorded yet; run `python scripts/record_cassette.py` after the quota resets.

## Not validated here

- Container runtime locally (CI covers the build and health check).
- PostgreSQL under Compose.
- Real Tesseract OCR.
- SSO, external ticket delivery and multi-process deployment.
