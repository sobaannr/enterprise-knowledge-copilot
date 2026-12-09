"""Record one live incident investigation against Gemini for tests/test_cassette.py.

Usage:  python scripts/record_cassette.py
Reads GEMINI_API_KEY from .env through Settings; the key is sent only in a request header and is never
written to the cassette. Uses a throwaway SQLite database and 128-dimension embeddings to keep the file small.
Re-record whenever prompts, schemas or the retrieval pipeline change.
"""

import hashlib
import json
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from copilot.api import create_app  # noqa: E402
from copilot.config import Settings  # noqa: E402
from copilot.gemini import Gemini, GeminiError  # noqa: E402

QUESTION = "Which enterprise customers were affected by last week's login incident? Prepare follow-ups."
CASSETTE = ROOT / "tests" / "cassettes" / "incident_live.json"


def rounded(body):
    """Shrink a response for storage: round vectors and drop opaque thought signatures.

    Signatures are large base64 blobs the pipeline never reads; they can also trip secret scanners.
    """
    for embedding in body.get("embeddings", []):
        embedding["values"] = [round(v, 6) for v in embedding["values"]]
    for candidate in body.get("candidates", []):
        for part in candidate.get("content", {}).get("parts", []):
            part.pop("thoughtSignature", None)
    return body


def main():
    entries = []
    real = Gemini.post_once

    def recording(self, model, method, payload):
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        entry = {"method": method, "model": model, "request_sha256": digest}
        if method == "batchEmbedContents":
            entry["request_count"] = len(payload["requests"])
        try:
            body = real(self, model, method, payload)
        except GeminiError as error:
            entries.append({**entry, "error": type(error).__name__, "message": str(error)})
            raise
        entries.append({**entry, "response": rounded(json.loads(json.dumps(body)))})
        return body

    Gemini.post_once = recording
    with tempfile.TemporaryDirectory() as folder:
        settings = Settings(
            database_url=f"sqlite:///{Path(folder) / 'record.db'}",
            retrieval_backend="gemini",
            generation_backend="gemini",
            gemini_dimensions=128,
            seed_demo=True,
        )
        if not settings.gemini_api_key.get_secret_value():
            raise SystemExit("GEMINI_API_KEY is not set in .env")
        with TestClient(create_app(settings)) as client:
            response = client.post(
                "/api/runs",
                headers={"Authorization": f"Bearer {settings.admin_token}"},
                json={"question": QUESTION},
            )
    if response.status_code != 200:
        for e in entries:
            print(
                e["method"],
                e["model"],
                e.get("request_count", ""),
                e.get("error", "ok"),
                e.get("message", ""),
            )
        raise SystemExit(f"Live run failed ({response.status_code}): {response.text[:300]}")
    result = response.json()
    CASSETTE.parent.mkdir(parents=True, exist_ok=True)
    CASSETTE.write_text(
        json.dumps(
            {
                "recorded_at": datetime.now(UTC).isoformat(),
                "question": QUESTION,
                "generation_model": settings.gemini_generation_model,
                "fallback_models": settings.fallback_models(),
                "embedding_model": settings.gemini_embedding_model,
                "dimensions": settings.gemini_dimensions,
                "recorded_result": {
                    "answer_mode": result["answer_mode"],
                    "verification": {
                        k: result["verification"].get(k)
                        for k in ("passed", "accepted", "rejected", "notes_verified", "notes_fallback")
                    },
                    "note_basis": {d["customer_id"]: d.get("note_basis") for d in result["drafts"]},
                },
                "calls": entries,
            },
            indent=1,
        ),
        encoding="utf-8",
    )
    calls = [(e["method"], e["model"], "error" if "error" in e else "ok") for e in entries]
    print(
        json.dumps(
            {"saved": str(CASSETTE), "calls": calls, **json.loads(CASSETTE.read_text())["recorded_result"]},
            indent=1,
        )
    )


if __name__ == "__main__":
    main()
