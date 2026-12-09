"""A bounded LangGraph workflow. Retrieved text is evidence, never executable instructions."""

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from time import perf_counter
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy import select

from copilot.models import Customer, Impact, Incident, Order, Subscription
from copilot.query import decompose_question
from copilot.retrieval import search_documents, visible_documents
from copilot.security import guard_question, injection_signals

RETRIEVED_SOURCE_LIMIT = 4
ELIGIBLE_TIERS = {"enterprise"}  # POL-12: follow-ups go to active enterprise customers.
CATEGORY_TERMS = {
    "authentication": r"\b(login|log.in|saml|sso|sign.in|mfa|authentication)\b",
    "billing": r"\b(billing|invoices?|charges?|payments?|renewals?)\b",
    "data": r"\b(exports?|data|csv|sync)\b",
}


def mentioned_categories(question):
    return [category for category, pattern in CATEGORY_TERMS.items() if re.search(pattern, question, re.I)]


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def aware(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def with_note(draft, note, basis):
    """Replace the editable note at the start of a draft body; the policy-controlled remainder is kept."""
    if "note" not in draft or not draft["body"].startswith(draft["note"]):
        raise ValueError("Draft does not have an editable note")
    return {**draft, "note": note, "note_basis": basis, "body": note + draft["body"][len(draft["note"]) :]}


def retrieved_sources(hits, linked_ids):
    """Search hits outside the incident's linked documents become supporting, non-authoritative sources."""
    sources = []
    for hit in hits:
        if hit["document_id"] in linked_ids or len(sources) >= RETRIEVED_SOURCE_LIMIT:
            continue
        sources.append(
            {
                "id": hit["parent_id"],
                "document_id": hit["document_id"],
                "title": hit["title"],
                "kind": hit["kind"],
                "revision": hit["revision"],
                "authority": "retrieved",
                "excerpt": hit["excerpt"],
            }
        )
    return sources


def incident_snapshot(session, tenant, incident_id, user=None):
    incident = session.scalar(select(Incident).where(Incident.id == incident_id, Incident.tenant == tenant))
    if not incident:
        raise ValueError("Incident not found")
    impacts = list(
        session.scalars(select(Impact).where(Impact.incident_id == incident_id).order_by(Impact.id))
    )
    doc_ids = {incident.report_id, incident.workaround_id, incident.policy_id} | {
        x.evidence_id for x in impacts
    }
    docs = sorted(visible_documents(session, tenant, user, document_ids=list(doc_ids)), key=lambda d: d.id)
    doc_map = {d.id: d for d in docs}
    customers = []
    for impact in impacts:
        customer = session.scalar(
            select(Customer).where(Customer.id == impact.customer_id, Customer.tenant == tenant)
        )
        if not customer:
            continue
        subscription = session.scalar(select(Subscription).where(Subscription.customer_id == customer.id))
        orders = list(
            session.scalars(select(Order).where(Order.customer_id == customer.id).order_by(Order.id))
        )
        customers.append(
            {
                "id": customer.id,
                "name": customer.name,
                "account_manager": customer.account_manager,
                "tier": subscription.tier if subscription else None,
                "status": subscription.status if subscription else None,
                "subscription_id": subscription.id if subscription else None,
                "certainty": impact.certainty,
                "failed_logins": impact.failed_logins,
                "impact_summary": impact.impact_summary or f"{impact.failed_logins} failed logins",
                "evidence_id": impact.evidence_id if impact.evidence_id in doc_map else None,
                "impact_id": impact.id,
                "orders": [{"id": o.id, "description": o.description, "status": o.status} for o in orders],
            }
        )
    return {
        "incident": {
            "id": incident.id,
            "title": incident.title,
            "category": incident.category,
            "started_at": aware(incident.started_at).isoformat(),
            "ended_at": aware(incident.ended_at).isoformat(),
            "report_id": incident.report_id,
            "workaround_id": incident.workaround_id,
            "policy_id": incident.policy_id,
            "workaround_approved": incident.workaround_approved,
        },
        "documents": [
            {
                "id": d.id,
                "title": d.title,
                "body": d.body,
                "revision": d.revision,
                "kind": d.kind,
                "superseded_by": d.superseded_by,
            }
            for d in docs
        ],
        "customers": customers,
    }


def screen_notes(drafts, candidates):
    """Keep one well-formed note per eligible draft; anything else falls back to the template note."""
    by_customer, duplicates = {}, set()
    for note in candidates:
        if note["customer_id"] in by_customer:
            duplicates.add(note["customer_id"])
        by_customer[note["customer_id"]] = note
    notes, fallbacks = [], {}
    for draft in drafts:
        note = by_customer.get(draft["customer_id"])
        if note is None:
            fallbacks[draft["customer_id"]] = "missing"
        elif draft["customer_id"] in duplicates:
            fallbacks[draft["customer_id"]] = "duplicate"
        elif not set(note["source_ids"]) <= set(draft["source_ids"]):
            fallbacks[draft["customer_id"]] = "cited_outside_customer_evidence"
        elif injection_signals(note["text"]):
            fallbacks[draft["customer_id"]] = "blocked_pattern"
        else:
            notes.append(note)
    return notes, fallbacks


class State(TypedDict, total=False):
    subqueries: list[str]
    question: str
    incident_id: str | None
    now: datetime
    snapshot: dict
    evidence: list
    result: dict
    error: str


def build_workflow(session, settings, user):
    def resolve(state):
        guard_question(state["question"])
        query = select(Incident).where(Incident.tenant == user.tenant)
        incident_id = state.get("incident_id")
        match = re.search(r"\bINC-\d+\b", state["question"], re.I)
        if not incident_id and match:
            incident_id = f"{user.tenant}:{match[0].upper()}"
        if incident_id:
            query = query.where(Incident.id == incident_id)
        elif "last week" in state["question"].lower():
            today = state["now"].astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
            monday = today - timedelta(days=today.weekday())
            query = query.where(
                Incident.started_at >= monday - timedelta(days=7), Incident.started_at < monday
            )
            categories = mentioned_categories(state["question"])
            if categories:
                query = query.where(Incident.category.in_(categories))
        else:
            return {
                "error": "Choose an incident or ask about a specific incident (for example INC-1042 or last "
                "week's login incident). This workflow supports incident follow-up, not arbitrary questions."
            }
        incidents = list(session.scalars(query.order_by(Incident.started_at)))
        if len(incidents) > 1:
            choices = "; ".join(f"{i.id.split(':')[-1]} ({i.title})" for i in incidents)
            return {"error": f"Several incidents match: {choices}. Select one from the incident list."}
        if not incidents:
            return {"error": "No unique incident matches. Select a specific incident from the incident list."}
        return {"snapshot": incident_snapshot(session, user.tenant, incidents[0].id, user)}

    def decompose(state):
        return {"subqueries": decompose_question(state["question"], state["snapshot"]["incident"])}

    def retrieve(state):
        return {
            "evidence": search_documents(
                session, settings, user.tenant, state["question"], user=user, subqueries=state["subqueries"]
            )
        }

    def synthesize(state):
        snapshot = state["snapshot"]
        incident = snapshot["incident"]
        docs = {d["id"]: d for d in snapshot["documents"]}
        sources = [
            {
                "id": d["id"],
                "title": d["title"],
                "kind": d["kind"],
                "revision": d["revision"],
                "authority": "linked",
                "excerpt": d["body"],
                **({"superseded_by": d["superseded_by"]} if d["superseded_by"] else {}),
            }
            for d in docs.values()
        ]
        findings, gaps, conflicts, drafts = [], [], [], []
        for key in ["report_id", "workaround_id", "policy_id"]:
            if incident[key] not in docs:
                gaps.append(
                    {
                        "code": "missing_document",
                        "message": f"Required source {incident[key]} is unavailable.",
                    }
                )
        if not incident["workaround_approved"]:
            gaps.append({"code": "unapproved_workaround", "message": "No approved workaround is available."})
        can_draft = not gaps
        workaround = docs.get(incident["workaround_id"])
        policy = docs.get(incident["policy_id"])
        for d in docs.values():
            # Supersession is document metadata, so any incident's linked guidance conflicts are reported.
            if d["superseded_by"] and policy and workaround:
                refs = [d["id"]] + [
                    r for r in [d["superseded_by"], workaround["id"], policy["id"]] if r in docs
                ]
                conflicts.append(
                    {
                        "code": "superseded_guidance",
                        "message": f"{d['title']} contains guidance superseded by "
                        f"{d['superseded_by'].split(':')[-1]}. Use the approved procedure only.",
                        "source_ids": list(dict.fromkeys(refs)),
                    }
                )
        affected, suspected, excluded = [], [], []
        for c in snapshot["customers"]:
            record_id = "record:" + c["id"]
            sources.append(
                {
                    "id": record_id,
                    "title": f"Customer, subscription and impact · {c['name']}",
                    "kind": "record",
                    "revision": None,
                    "authority": "record",
                    "excerpt": json.dumps(c, sort_keys=True),
                }
            )
            if c["tier"] is None or c["status"] is None:
                gaps.append(
                    {"code": "missing_subscription", "message": f"{c['name']}: subscription data missing."}
                )
                excluded.append({**c, "reason": "Subscription could not be verified"})
                continue
            if c["tier"] not in ELIGIBLE_TIERS or c["status"] != "active":
                excluded.append({**c, "reason": "Not an active enterprise subscription"})
                continue
            if c["certainty"] != "confirmed":
                suspected.append(c)
                gaps.append(
                    {"code": "unverified_impact", "message": f"{c['name']}: impact remains unverified."}
                )
                continue
            affected.append(c)
            source_ids = [record_id]
            if c["evidence_id"]:
                source_ids.append(c["evidence_id"])
            findings.append(
                {
                    "text": f"{c['name']} is a confirmed affected active enterprise customer. "
                    f"Observed impact: {c['impact_summary']}.",
                    "source_ids": source_ids,
                    "basis": "structured_record",
                }
            )
            if not c["account_manager"]:
                gaps.append(
                    {"code": "missing_account_manager", "message": f"{c['name']}: account manager missing."}
                )
            if not c["evidence_id"]:
                gaps.append(
                    {"code": "missing_impact_evidence", "message": f"{c['name']}: impact source unavailable."}
                )
            if can_draft and c["account_manager"] and c["evidence_id"]:
                refs = source_ids + [incident["report_id"], incident["workaround_id"], incident["policy_id"]]
                note = (
                    f"Confirm recovery with {c['name']} following {incident['title']}. "
                    f"Observed impact: {c['impact_summary']}."
                )
                drafts.append(
                    {
                        "customer_id": c["id"],
                        "customer_name": c["name"],
                        "assigned_to": c["account_manager"],
                        "title": f"Follow up: {incident['id'].split(':')[-1]} / {c['name']}",
                        "note": note,
                        "note_basis": "template",
                        "body": f"{note}\n\nApproved procedure:\n{workaround['body']}\n\n"
                        f"Sources: {', '.join(refs)}",
                        "source_ids": refs,
                    }
                )
        if workaround and incident["workaround_approved"]:
            findings.append(
                {"text": workaround["body"], "source_ids": [workaround["id"]], "basis": "verbatim"}
            )
        # Retrieval contributes supporting context for the cited answer. It cannot change eligibility,
        # drafts or the approval evidence digest, which stay bound to the incident's linked records.
        sources.extend(retrieved_sources(state["evidence"], set(docs)))
        return {
            "result": {
                "status": "ready" if drafts else "needs_information",
                "incident": incident,
                "summary": f"{len(affected)} confirmed affected enterprise customers; "
                f"{len(suspected)} require investigation. {len(drafts)} follow-up drafts prepared.",
                "findings": findings,
                "affected_customers": affected,
                "suspected_customers": suspected,
                "excluded_customers": excluded,
                "gaps": gaps,
                "conflicts": conflicts,
                "sources": sources,
                "subqueries": state["subqueries"],
                "drafts": drafts,
                "retrieval_mode": settings.retrieval_backend,
                "answer_mode": "deterministic_evidence_templates",
                "time_basis": "Previous calendar week, Monday–Sunday, UTC; subscription status is current.",
            }
        }

    def generate(state):
        if settings.generation_backend != "gemini":
            return {}
        from copilot.gemini import generate_incident_answer

        result = state["result"]
        eligible = [
            {
                "customer_id": d["customer_id"],
                "customer_name": d["customer_name"],
                "account_manager": d["assigned_to"],
                "allowed_source_ids": d["source_ids"],
            }
            for d in result["drafts"]
        ]
        candidate = generate_incident_answer(settings, state["question"], result["sources"], eligible)
        result["candidate_claims"] = [c.model_dump() for c in candidate.claims]
        result["candidate_notes"] = [n.model_dump() for n in candidate.ticket_notes]
        result["answer_mode"] = "gemini"
        return {"result": result}

    def verify(state):
        result = state["result"]
        sources = {s["id"]: s for s in result["sources"]}
        errors = []
        for item in result["findings"] + result["drafts"]:
            if not item["source_ids"] or any(ref not in sources for ref in item["source_ids"]):
                errors.append("Unresolved source reference")
            if item.get("basis") == "verbatim" and item["text"] != sources[item["source_ids"][0]]["excerpt"]:
                errors.append("Verbatim evidence mismatch")
        result["verification"] = {
            "passed": not errors,
            "errors": errors,
            "method": "Source resolution and exact template provenance; no LLM judge.",
            "limitations": "Does not independently establish whether source records are true. "
            "Conflict detection covers the seeded MFA rule only.",
        }
        if settings.generation_backend == "gemini":
            from copilot import gemini

            claims = result.pop("candidate_claims", [])
            notes, fallbacks = screen_notes(result["drafts"], result.pop("candidate_notes", []))
            items = [{"type": "answer_claim", **c} for c in claims] + [
                {"type": "ticket_note", "text": n["text"], "source_ids": n["source_ids"]} for n in notes
            ]
            supported = gemini.judge(settings, items, result["sources"])
            accepted = [
                {**c, "basis": "gemini_verified"}
                for c, ok in zip(claims, supported[: len(claims)], strict=True)
                if ok
            ]
            rejected = [i for i, ok in enumerate(supported[: len(claims)]) if not ok]
            drafts = {d["customer_id"]: d for d in result["drafts"]}
            for note, ok in zip(notes, supported[len(claims) :], strict=True):
                if ok:
                    drafts[note["customer_id"]] = {
                        **with_note(drafts[note["customer_id"]], note["text"], "gemini_verified"),
                        "note_source_ids": note["source_ids"],
                    }
                else:
                    fallbacks[note["customer_id"]] = "not_supported_by_cited_sources"
            for customer_id, reason in fallbacks.items():
                drafts[customer_id] = {**drafts[customer_id], "note_fallback_reason": reason}
            result["drafts"] = list(drafts.values())
            result["ai_findings"] = accepted
            if not claims or rejected:
                errors.append(
                    "Gemini answer contained unsupported claims or no supported answer; retry analysis."
                )
            result["verification"] = {
                "accepted": len(accepted),
                "rejected": len(rejected),
                "rejected_claim_indices": rejected,
                "unsupported_claim_rate": len(rejected) / len(claims) if claims else 0,
                "notes_verified": sum(d.get("note_basis") == "gemini_verified" for d in drafts.values()),
                "notes_fallback": fallbacks,
                "method": "Citation membership plus a separate Gemini support check of answer claims and "
                "AI-written ticket notes. Unsupported notes fall back to the deterministic template.",
                "limitations": "The second model can miss unsupported claims; this is not proof of truth. "
                "Retrieved passages are supporting context and cannot change eligibility or drafts.",
                "passed": not errors,
                "errors": errors,
            }
        if errors:
            result["drafts"] = []
            result["status"] = "verification_failed"
            result["summary"] = "Verification needs attention. No actionable proposal was saved."
        return {"result": result}

    def clarify(state):
        return {
            "result": {
                "status": "needs_information",
                "summary": state["error"],
                "drafts": [],
                "findings": [],
                "sources": [],
                "gaps": [],
                "conflicts": [],
            }
        }

    graph = StateGraph(State)
    for name, node in [
        ("resolve", resolve),
        ("decompose", decompose),
        ("retrieve", retrieve),
        ("synthesize", synthesize),
        ("generate", generate),
        ("verify", verify),
        ("clarify", clarify),
    ]:

        def timed(state, _node=node, _name=name):
            from copilot.monitoring import active

            started = perf_counter()
            try:
                return _node(state)
            finally:
                trace = active.get()
                if trace is not None:
                    trace.setdefault("stage_latency_ms", {})[_name] = round(
                        (perf_counter() - started) * 1000, 2
                    )

        graph.add_node(name, timed)
    graph.add_edge(START, "resolve")
    graph.add_conditional_edges("resolve", lambda state: "clarify" if state.get("error") else "decompose")
    graph.add_edge("decompose", "retrieve")
    graph.add_edge("retrieve", "synthesize")
    graph.add_edge("synthesize", "generate")
    graph.add_edge("generate", "verify")
    graph.add_edge("verify", END)
    graph.add_edge("clarify", END)
    return graph.compile()
