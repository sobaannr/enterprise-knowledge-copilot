"""Replay a recorded live Gemini investigation (scripts/record_cassette.py) through the real pipeline.

Unlike the scripted mock in test_gemini.py, these are real model outputs: they show the prompts, schemas and
parsers accept what Gemini actually returns, including any model fallback seen while recording. Replay is
strict: every call must match the recorded method, model and batch size, in order, and all must be used.
"""

import json
from collections import OrderedDict
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from copilot.api import create_app
from copilot.config import Settings
from copilot.gemini import Gemini, GeminiError, ModelUnavailable

CASSETTE = Path(__file__).parent / "cassettes" / "incident_live.json"

pytestmark = pytest.mark.skipif(
    not CASSETTE.exists(), reason="No recorded live run yet: python scripts/record_cassette.py"
)


@pytest.fixture
def cassette():
    return json.loads(CASSETTE.read_text(encoding="utf-8"))


def test_recorded_live_investigation_replays(tmp_path, monkeypatch, cassette):
    calls = list(cassette["calls"])

    def replay(self, model, method, payload):
        assert calls, f"Unrecorded extra call: {method} {model}"
        entry = calls.pop(0)
        assert (method, model) == (entry["method"], entry["model"])
        if method == "batchEmbedContents":
            assert len(payload["requests"]) == entry["request_count"]
        if "error" in entry:
            kind = ModelUnavailable if entry["error"] == "ModelUnavailable" else GeminiError
            raise kind(entry["message"])
        return entry["response"]

    monkeypatch.setattr(Gemini, "post_once", replay)
    monkeypatch.setattr("copilot.gemini_retrieval._INDEXES", OrderedDict())  # vectors come from the cassette
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'replay.db'}",
        admin_token="test-admin-token-123",
        reader_token="test-reader-token-123",
        retrieval_backend="gemini",
        generation_backend="gemini",
        gemini_api_key=SecretStr("replay-not-a-key"),
        gemini_generation_model=cassette["generation_model"],
        gemini_fallback_models=",".join(cassette["fallback_models"]),
        gemini_embedding_model=cassette["embedding_model"],
        gemini_dimensions=cassette["dimensions"],
        _env_file=None,
    )
    with TestClient(create_app(settings)) as client:
        response = client.post(
            "/api/runs",
            headers={"Authorization": "Bearer test-admin-token-123"},
            json={"question": cassette["question"]},
        )
    assert response.status_code == 200, response.text
    assert not calls, f"{len(calls)} recorded calls were not replayed"
    result = response.json()
    expected = cassette["recorded_result"]
    assert result["answer_mode"] == expected["answer_mode"] == "gemini"
    for key, value in expected["verification"].items():
        assert result["verification"].get(key) == value, key
    assert {d["customer_id"]: d.get("note_basis") for d in result["drafts"]} == expected["note_basis"]
    # Whatever the model wrote, every accepted claim and AI note cites only evidence the run supplied.
    source_ids = {s["id"] for s in result["sources"]}
    for finding in result.get("ai_findings", []):
        assert set(finding["source_ids"]) <= source_ids
