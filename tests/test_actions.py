from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import func, select

from copilot.actions import decide
from copilot.auth import Principal
from copilot.models import AuditEvent, Document, Proposal, Ticket, utcnow
from tests.conftest import analyze


def approve(client, admin, proposal, **changes):
    return client.post(
        f"/api/proposals/{proposal['id']}/decision",
        headers=admin,
        json={"digest": proposal["digest"], "decision": "approve", **changes},
    )


def test_auth_and_roles(client, admin, analyst):
    assert client.get("/api/tickets").status_code == 401
    proposal = analyze(client, analyst)["proposal"]
    assert approve(client, analyst, proposal).status_code == 403
    assert client.get("/api/audit", headers=analyst).status_code == 403
    assert approve(client, admin, proposal).status_code == 200


def test_exact_digest_and_idempotency_across_runs(client, admin):
    proposal = analyze(client, admin)["proposal"]
    assert approve(client, admin, proposal, digest="0" * 64).status_code == 409
    first = approve(client, admin, proposal)
    assert first.status_code == 200, first.text
    assert len(first.json()["tickets"]) == 2
    assert approve(client, admin, proposal).json() == first.json()
    second_proposal = analyze(client, admin)["proposal"]
    second = approve(client, admin, second_proposal)
    assert second.status_code == 200, second.text
    assert {t["id"] for t in first.json()["tickets"]} == {t["id"] for t in second.json()["tickets"]}
    assert len(client.get("/api/tickets", headers=admin).json()) == 2
    events = client.get("/api/audit", headers=admin).json()
    executions = [e for e in events if e["action"] == "proposal.executed"]
    assert len(executions) == 2
    assert len(executions[0]["details"]["reused_ticket_ids"]) == 2


def test_stale_evidence_and_expiration(client, app, admin):
    proposal = analyze(client, admin)["proposal"]
    with app.state.sessions() as session:
        session.get(Document, "acme:KB-208").revision += 1
        session.commit()
    assert approve(client, admin, proposal).status_code == 409
    fresh = analyze(client, admin)["proposal"]
    with app.state.sessions() as session:
        session.get(Proposal, fresh["id"]).expires_at = utcnow() - timedelta(seconds=1)
        session.commit()
    assert approve(client, admin, fresh).status_code == 409
    assert not client.get("/api/tickets", headers=admin).json()


def test_rejection_cannot_execute(client, admin):
    proposal = analyze(client, admin)["proposal"]
    assert approve(client, admin, proposal, decision="reject").status_code == 200
    assert approve(client, admin, proposal).status_code == 409
    assert not client.get("/api/tickets", headers=admin).json()


def test_payload_tampering_fails_closed(client, app, admin):
    proposal = analyze(client, admin)["proposal"]
    with app.state.sessions() as session:
        saved = session.get(Proposal, proposal["id"])
        saved.payload = {**saved.payload, "tickets": []}
        session.commit()
    assert approve(client, admin, proposal).status_code == 409


def test_parallel_approval_never_duplicates(client, app, admin):
    proposal = analyze(client, admin)["proposal"]

    def execute(_):
        with app.state.sessions() as session:
            try:
                return decide(
                    session,
                    Principal("operator", "acme", "operator"),
                    proposal["id"],
                    proposal["digest"],
                    "approve",
                )
            except HTTPException as exc:
                assert exc.status_code == 409
                return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(execute, range(4)))
    assert any(results)
    with app.state.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Ticket)) == 2
        assert (
            session.scalar(
                select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "proposal.executed")
            )
            == 1
        )


def test_cross_tenant_cannot_decide(client, app, admin):
    proposal = analyze(client, admin)["proposal"]
    with app.state.sessions() as session:
        try:
            decide(
                session,
                Principal("other", "other", "operator"),
                proposal["id"],
                proposal["digest"],
                "approve",
            )
            raise AssertionError("Cross-tenant decision succeeded")
        except HTTPException as exc:
            assert exc.status_code == 404


def test_note_edits_change_only_the_note_and_keep_retries_idempotent(client, admin):
    result = analyze(client, admin)
    proposal = result["proposal"]
    original = {d["customer_id"]: d for d in result["drafts"]}
    assert all(d["note_basis"] == "template" for d in original.values())
    url = f"/api/proposals/{proposal['id']}/decision"
    bad = [
        {"notes": {"acme:cedar": "Not in this proposal"}},
        {"notes": {"acme:atlas": "x"}, "decision": "reject"},
        {"notes": {"acme:atlas": ""}},
    ]
    for change in bad:
        body = {"digest": proposal["digest"], "decision": "approve", **change}
        assert client.post(url, headers=admin, json=body).status_code == 422, change
    edit = {"acme:northstar": "  Escalate to Maya before Friday.  "}
    first = approve(client, admin, proposal, notes=edit)
    assert first.status_code == 200, first.text
    tickets = {t["customer_id"]: t for t in first.json()["tickets"]}
    northstar, atlas = tickets["acme:northstar"], tickets["acme:atlas"]
    suffix = original["acme:northstar"]["body"][len(original["acme:northstar"]["note"]) :]
    assert northstar["body"] == "Escalate to Maya before Friday." + suffix
    assert atlas["body"] == original["acme:atlas"]["body"]
    assert northstar["title"] == original["acme:northstar"]["title"]
    receipt = first.json()["proposal"]
    assert receipt["digest"] != proposal["digest"]
    assert receipt["payload"]["reviewed_digest"] == proposal["digest"]
    # A network retry with the digest the operator reviewed returns the same receipt.
    assert approve(client, admin, proposal, notes=edit).json() == first.json()
    assert approve(client, admin, receipt).json() == first.json()
