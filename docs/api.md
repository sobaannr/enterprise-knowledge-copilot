# API

Every `/api/*` route needs `Authorization: Bearer <token>`: a personal token from `copilot user add`, or a shared role token in development. `/health` and the static UI are public. Every response carries `X-Request-ID`, which echoes a valid supplied ID. Interactive docs are at `/docs`, and the schema at `/openapi.json`.

```shell
curl http://127.0.0.1:8000/api/runs \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"question":"Which enterprise customers were affected by the billing incident?","incident_id":"acme:INC-1057"}'

curl http://127.0.0.1:8000/api/proposals/PROPOSAL_ID/decision \
  -H "Authorization: Bearer $OPERATOR_TOKEN" -H "Content-Type: application/json" \
  -d '{"digest":"EXACT_DIGEST_FROM_PROPOSAL","decision":"approve","notes":{"acme:orbit":"Confirm the duplicate charge was refunded."}}'

curl http://127.0.0.1:8000/api/documents \
  -H "Authorization: Bearer $OPERATOR_TOKEN" -H "Content-Type: application/json" \
  -d '{"id":"KB-600","title":"Export retry guide","kind":"support","body":"If scheduled exports are delayed, rerun them after the queue drains."}'
```

| Endpoint | Role | Behaviour |
|---|---|---|
| `GET /health` | Public | Database connectivity and retrieval backend |
| `GET /api/me` | Any | Actor, role, tenant, backends, generation, fallback and embedding models. Never keys |
| `GET /api/incidents` | Any | Incidents with category and time window |
| `GET /api/search?q=` | Any | Parent contexts with child matches. Filters: repeated `kinds`, repeated `document_ids`, `min_revision` |
| `POST /api/answers` | Any | Cited knowledge answer with a separate support check |
| `GET /api/sources/{id}` | Any | Current visible, non-quarantined document |
| `POST /api/documents` | Operator | Create or revise a text document. Returns `id`, `revision`, `quarantined` and `signals` |
| `POST /api/runs` | Any | Investigate an incident and save a reviewable proposal |
| `POST /api/runs/stream` | Any | Same, as SSE `progress`, `result` and `error` events |
| `GET /api/runs/{id}` | Owner | Saved result; source access is rechecked |
| `POST /api/proposals/{id}/decision` | Operator | Approve (optionally with `notes`) or reject an exact digest |
| `GET /api/tickets` | Any | Ticket ledger entries whose evidence is still readable |
| `GET /api/audit` | Operator | Latest 200 audit events |
| `GET /api/conversations/{id}` | Owner | Up to 100 user turns |
| `GET /api/metrics` | Operator | Count, p50/p95, error rate and the latest 200 operations (stages, provider attempts, fallbacks, degraded stages, cost) |

## Investigation result

The `result` event, or the `/api/runs` body, contains:

- `summary`, `findings`, `gaps` and `conflicts` (each with a `code`, such as `superseded_guidance`);
- `sources`, each with an `authority` of `linked`, `record` or `retrieved`, plus `superseded_by` where relevant;
- `ai_findings`, the verified Gemini claims;
- `drafts`, each with `note`, `note_basis` (`gemini_verified`, `template` or `operator_edited`) and, where relevant, `note_fallback_reason`;
- `verification` (`passed`, `accepted`, `rejected`, `notes_verified`, `notes_fallback`);
- `proposal` (`id`, `digest`, `expires_at`) and `conversation_id`.

An ambiguous or unresolvable question returns `status: "needs_information"` with a summary listing the matching incidents, and no proposal. Analyses only prepare drafts; there is no endpoint that skips approval.

## Decisions

`decision` is `approve` or `reject`. On approve, `notes` maps customer IDs to replacement note text of 1 to 4000 characters. Only the note changes; the procedure, sources, title and assignee are fixed. The digest is recomputed and `reviewed_digest` keeps the one the operator reviewed, so a retry with either returns the same receipt. Notes for customers outside the proposal, or notes sent with `reject`, return 422.

## Errors

| Status | Meaning |
|---|---|
| 401 | Missing or invalid token |
| 403 | Wrong role or no access |
| 404 | Resource not visible to you |
| 409 | Proposal changed, expired, stale or already decided differently |
| 422 | Request validation error |
| 400 | Detected malicious question |
| 503 | Provider or retrieval failure. The message is sanitised, for example a quota reset time |

Once an SSE stream starts, errors arrive as `error` events and no tickets are created.
