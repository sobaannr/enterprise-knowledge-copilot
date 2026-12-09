import json
import os
import subprocess
import sys

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from copilot.config import Settings
from copilot.gemini import Answer, Claim, Gemini, GeminiError, Rewrite, verify_claims
from copilot.gemini_retrieval import cached_vectors
from copilot.models import AuditEvent, Document, EmbeddingCache
from tests.conftest import analyze


@pytest.fixture
def gemini_app(app, monkeypatch):
    settings = app.state.settings
    settings.retrieval_backend = "gemini"
    settings.generation_backend = "gemini"
    settings.gemini_api_key = SecretStr("test-key-not-real")
    calls = []
    # Tests may override: "notes" (eligible -> notes), "claim_source" (sources -> id), "reject_types".
    options = app.state.gemini_options = {}

    def respond(self, model, method, payload):
        calls.append((method, payload))
        if method == "batchEmbedContents":
            return {
                "embeddings": [
                    {"values": [1.0] + [0.0] * (settings.gemini_dimensions - 1)} for _ in payload["requests"]
                ]
            }
        instruction = payload["systemInstruction"]["parts"][0]["text"]
        data = json.loads(payload["contents"][0]["parts"][0]["text"])
        if instruction.startswith("Rewrite"):
            output = {"query": data["question"]}
        elif instruction.startswith("Rank"):
            output = {"chunk_ids": [c["chunk_id"] for c in data["chunks"]]}
        elif instruction.startswith("Answer"):
            pick = options.get(
                "claim_source", lambda sources: next(s for s in sources if "KB-208" in s["id"])
            )
            output = {
                "claims": [
                    {
                        "text": "The approved workaround refreshes SAML metadata.",
                        "source_ids": [pick(data["sources"])["id"]],
                    }
                ]
            }
            if "eligible_customers" in data:

                def default_notes(eligible):
                    return [
                        {
                            "customer_id": c["customer_id"],
                            "text": f"AI note: {c['customer_name']} saw failed SAML logins; confirm recovery.",
                            "source_ids": c["allowed_source_ids"][:1],
                        }
                        for c in eligible
                    ]

                output["ticket_notes"] = options.get("notes", default_notes)(data["eligible_customers"])
        else:
            rejected = options.get("reject_types", set())
            output = {
                "verdicts": [
                    {"claim_index": i, "supported": item.get("type") not in rejected}
                    for i, item in enumerate(data["claims"])
                ]
            }
        part = {"text": json.dumps(output)}
        return {"candidates": [{"finishReason": "STOP", "content": {"parts": [part]}}]}

    monkeypatch.setattr(Gemini, "post", respond)
    return calls


def test_gemini_workflow_and_approval(client, app, admin, gemini_app):
    result = analyze(client, admin)
    assert result["answer_mode"] == "gemini"
    assert result["verification"]["passed"]
    assert result["ai_findings"][0]["source_ids"] == ["acme:KB-208"]
    assert "action_plan" not in result
    assert len(result["drafts"]) == 2
    for draft in result["drafts"]:
        assert draft["note_basis"] == "gemini_verified"
        assert draft["body"].startswith("AI note: " + draft["customer_name"])
        assert "Approved procedure:" in draft["body"]
    assert result["verification"]["notes_verified"] == 2
    assert client.get("/api/tickets", headers=admin).json() == []
    proposal = result["proposal"]
    decision = {"digest": proposal["digest"], "decision": "approve"}
    path = f"/api/proposals/{proposal['id']}/decision"
    first = client.post(path, headers=admin, json=decision)
    assert first.status_code == 200
    assert client.post(path, headers=admin, json=decision).json() == first.json()
    assert len(first.json()["tickets"]) == 2
    assert first.json()["tickets"][0]["body"].startswith("AI note: ")
    # Rewrite, rerank, answer with ticket notes, verification. No separate planning call.
    assert sum(method == "generateContent" for method, _ in gemini_app) == 4


def test_unsupported_and_out_of_scope_notes_fall_back_to_template(client, app, admin, gemini_app):
    def notes(eligible):
        first, second = eligible
        return [
            {**_note(first), "source_ids": second["allowed_source_ids"][:1]},  # another customer's record
            _note(second),
            _note({"customer_id": "acme:cedar", "customer_name": "Cedar", "allowed_source_ids": ["x"]}),
        ]

    app.state.gemini_options["notes"] = notes
    result = analyze(client, admin)
    assert result["status"] == "ready"
    fallback = result["verification"]["notes_fallback"]
    assert list(fallback.values()) == ["cited_outside_customer_evidence"]
    assert {d["customer_id"] for d in result["drafts"]} == {"acme:northstar", "acme:atlas"}
    bases = {d["customer_id"]: d["note_basis"] for d in result["drafts"]}
    assert sorted(bases.values()) == ["gemini_verified", "template"]

    app.state.gemini_options.clear()
    app.state.gemini_options["reject_types"] = {"ticket_note"}
    result = analyze(client, admin)
    assert result["status"] == "ready" and result["verification"]["passed"]
    assert all(d["note_basis"] == "template" for d in result["drafts"])
    assert all(d["body"].startswith("Confirm recovery with") for d in result["drafts"])
    assert set(result["verification"]["notes_fallback"].values()) == {"not_supported_by_cited_sources"}


def _note(customer):
    return {
        "customer_id": customer["customer_id"],
        "text": f"AI note for {customer['customer_name']}.",
        "source_ids": customer["allowed_source_ids"][:1],
    }


def test_retrieved_passages_reach_the_cited_answer(client, app, admin, gemini_app):
    with app.state.sessions() as session:
        session.add(
            Document(
                id="acme:PM-7",
                tenant="acme",
                title="INC-1042 postmortem addendum",
                kind="incident",
                body="INC-1042 SAML login postmortem: certificate cache entries now expire after five minutes.",
            )
        )
        session.commit()
    app.state.gemini_options["claim_source"] = lambda sources: next(
        s for s in sources if s.get("document_id") == "acme:PM-7"
    )
    result = analyze(client, admin)
    retrieved = [s for s in result["sources"] if s["authority"] == "retrieved"]
    assert "acme:PM-7" in {s["document_id"] for s in retrieved}
    assert result["ai_findings"][0]["source_ids"][0].startswith("acme:PM-7@1:")
    # Retrieval adds answer context only: eligibility and ticket evidence are unchanged.
    assert len(result["drafts"]) == 2
    assert all("acme:PM-7" not in ref for d in result["drafts"] for ref in d["source_ids"])
    assert client.get(f"/api/runs/{result['id']}", headers=admin).status_code == 200
    with app.state.sessions() as session:
        session.get(Document, "acme:PM-7").visibility = "restricted"
        session.commit()
    assert client.get(f"/api/runs/{result['id']}", headers=admin).status_code == 403


def test_embeddings_reused_and_content_changes_invalidate(client, app, admin, gemini_app):
    query = {"q": "SAML metadata"}
    client.get("/api/search", headers=admin, params=query)
    count = sum(m == "batchEmbedContents" for m, _ in gemini_app)
    client.get("/api/search", headers=admin, params=query)
    assert sum(m == "batchEmbedContents" for m, _ in gemini_app) == count
    with app.state.sessions() as session:
        session.get(Document, "acme:KB-208").body += " New revision."
        session.commit()
    client.get("/api/search", headers=admin, params=query)
    assert sum(m == "batchEmbedContents" for m, _ in gemini_app) == count + 1


def test_embedding_cache_tenant_partition(client, app, gemini_app):
    with app.state.sessions() as session:
        for tenant in ["acme", "other"]:
            cached_vectors(session, app.state.settings, tenant, ["Same text"], "RETRIEVAL_DOCUMENT")
        assert session.scalar(select(func.count()).select_from(EmbeddingCache)) == 2


def test_missing_key_is_actionable_and_hidden(client, app, admin):
    app.state.settings.generation_backend = "gemini"
    app.state.settings.gemini_api_key = SecretStr("")
    response = client.post("/api/runs", headers=admin, json={"question": "Analyze INC-1042"})
    assert response.status_code == 503
    assert "GEMINI_API_KEY" in response.json()["detail"]
    assert not client.get("/api/tickets", headers=admin).json()


def test_invalid_citations_and_missing_verdicts_fail_closed(monkeypatch):
    settings = Settings(gemini_api_key=SecretStr("fake"), _env_file=None)
    from copilot.gemini import Verdict, Verification

    monkeypatch.setattr(
        Gemini, "generate", lambda *a, **k: Verification(verdicts=[Verdict(claim_index=0, supported=True)])
    )
    claims = [Claim(text="Unsupported", source_ids=["invented"])]
    accepted, metrics = verify_claims(settings, claims, [{"id": "real", "excerpt": "Text"}])
    assert not accepted and metrics["unsupported_claim_rate"] == 1
    claims = [Claim(text="Text", source_ids=["real"]), Claim(text="Text two", source_ids=["real"])]
    accepted, metrics = verify_claims(settings, claims, [{"id": "real", "excerpt": "Text"}])
    assert not accepted and metrics["rejected"] == 2


def test_operator_note_edit_is_audited(client, app, admin, gemini_app):
    proposal = analyze(client, admin)["proposal"]
    body = {"digest": proposal["digest"], "decision": "approve", "notes": {"acme:atlas": "Call Jon first."}}
    receipt = client.post(f"/api/proposals/{proposal['id']}/decision", headers=admin, json=body).json()
    atlas = next(t for t in receipt["tickets"] if t["customer_id"] == "acme:atlas")
    assert atlas["body"].startswith("Call Jon first.\n\nApproved procedure:")
    with app.state.sessions() as session:
        event = session.query(AuditEvent).filter_by(action="proposal.approved").one()
        assert event.details["edited_customer_ids"] == ["acme:atlas"]


def test_http_uses_header_and_redacts_provider_error(monkeypatch):
    settings = Settings(gemini_api_key=SecretStr("fake-secret"), _env_file=None)

    def respond(url, **kwargs):
        assert "fake-secret" not in url
        assert kwargs["headers"]["x-goog-api-key"] == "fake-secret"
        return httpx.Response(403, json={"error": {"message": "fake-secret"}})

    monkeypatch.setattr("copilot.gemini.httpx.post", respond)
    with pytest.raises(GeminiError) as error:
        Gemini(settings).generate("Rewrite", {}, Rewrite)
    assert "fake-secret" not in str(error.value)


def test_embedding_dimension_validation(monkeypatch):
    settings = Settings(gemini_api_key=SecretStr("fake"), _env_file=None)
    monkeypatch.setattr(Gemini, "post", lambda *a, **k: {"embeddings": [{"values": [1, 2]}]})
    with pytest.raises(GeminiError, match="dimensions"):
        Gemini(settings).embed(["test"], "RETRIEVAL_QUERY")


def test_rejected_ai_answer_blocks_proposals(client, app, admin, gemini_app, monkeypatch):
    from copilot import gemini

    monkeypatch.setattr(gemini, "judge", lambda settings, items, sources: [False] * len(items))
    result = analyze(client, admin)
    assert result["status"] == "verification_failed"
    assert result["proposal"] is None
    assert not result["drafts"]


def test_seed_cli_initializes_empty_database(tmp_path):
    env = {**os.environ, "COPILOT_DATABASE_URL": f"sqlite:///{tmp_path / 'fresh.db'}"}
    result = subprocess.run(
        [sys.executable, "-m", "copilot.cli", "seed"], env=env, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "fresh.db").exists()


def test_blocked_and_invalid_generation_are_errors(monkeypatch):
    settings = Settings(gemini_api_key=SecretStr("fake"), _env_file=None)
    monkeypatch.setattr(Gemini, "post", lambda *a, **k: {"candidates": [{"finishReason": "SAFETY"}]})
    with pytest.raises(GeminiError, match="blocked"):
        Gemini(settings).generate("Answer", {}, Answer)
