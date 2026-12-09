import json
from types import SimpleNamespace

from pydantic import SecretStr

from copilot import gemini_retrieval
from copilot.gemini import Gemini, GeminiError
from copilot.monitoring import operation
from copilot.retrieval import LexicalIndex, fuse, local_search, rewrite


def doc(id_, body, revision=1):
    return SimpleNamespace(
        id=id_, title=id_, kind="product", revision=revision, body=body, superseded_by=None
    )


def test_lexical_index_reuse_matches_single_search_and_synonyms():
    docs = [doc("a", "SAML login recovery refresh metadata"), doc("b", "Invoice billing duplicate void")]
    index = LexicalIndex(docs)
    assert index.search("metadata", 5) == local_search(docs, "metadata", 5)
    assert index.search("charged twice", 5) == []
    assert index.search(rewrite("charged twice"), 5)[0]["document_id"] == "b"
    assert "SAML" in rewrite("login problem")


def test_fusion_rewards_agreement():
    a, b, c = ({"chunk_id": key} for key in "abc")
    fused = fuse([[a, b], [b, c]])
    assert [row["chunk_id"] for row in fused][0] == "b"


def gemini_settings(app, respond):
    settings = app.state.settings
    settings.retrieval_backend = "gemini"
    settings.gemini_api_key = SecretStr("test-key-not-real")

    def post(self, model, method, payload):
        if method == "batchEmbedContents":
            return {"embeddings": [{"values": [1.0] + [0.0] * 767} for _ in payload["requests"]]}
        return respond(payload)

    return settings, post


def test_rewrite_and_rerank_failures_degrade_instead_of_failing(client, app, admin, monkeypatch):
    def respond(payload):
        raise GeminiError("Gemini service is temporarily unavailable after retries.")

    settings, post = gemini_settings(app, respond)
    monkeypatch.setattr(Gemini, "post", post)
    hits = client.get("/api/search", headers=admin, params={"q": "SAML metadata"}).json()
    assert hits and hits[0]["document_id"].startswith("acme:")
    docs = [doc("a", "SAML login recovery refresh metadata")]
    with app.state.sessions() as session, operation(app.state.sessions, admin_user(), "t") as trace:
        gemini_retrieval.gemini_search(session, settings, docs, "acme", "metadata", 5, [])
    assert trace["degraded_stages"] == ["rewrite", "rerank"]


def test_faiss_index_reused_until_corpus_changes(client, app, monkeypatch):
    def respond(payload):
        data = json.loads(payload["contents"][0]["parts"][0]["text"])
        text = json.dumps(
            {"query": data["question"]}
            if "question" in data and "chunks" not in data
            else {"chunk_ids": [c["chunk_id"] for c in data["chunks"]]}
        )
        return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": text}]}}]}

    settings, post = gemini_settings(app, respond)
    monkeypatch.setattr(Gemini, "post", post)
    monkeypatch.setattr(gemini_retrieval, "_INDEXES", type(gemini_retrieval._INDEXES)())
    docs = [doc("a", "SAML login recovery refresh metadata"), doc("b", "Invoice billing duplicate")]
    with app.state.sessions() as session, operation(app.state.sessions, admin_user(), "t") as trace:
        for _ in range(2):
            gemini_retrieval.gemini_search(session, settings, docs, "acme", "metadata", 5, [])
        gemini_retrieval.gemini_search(session, settings, docs + [doc("c", "New text")], "acme", "x", 5, [])
    assert trace["faiss_index_reused"] == 1
    assert len(gemini_retrieval._INDEXES) == 2


def admin_user():
    from copilot.auth import Principal

    return Principal("tester", "acme", "operator")
