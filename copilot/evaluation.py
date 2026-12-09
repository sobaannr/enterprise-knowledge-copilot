"""Reproducible regression evaluation over the seeded corpus.

Workflow cases check incident resolution, eligibility, drafts, gaps, conflicts and required sources.
Retrieval cases use paraphrased queries with one or more relevant documents and report hit rate, recall,
precision, MRR and nDCG at k. Adversarial cases insert an injected document inside a rolled-back
transaction and check that it never reaches results.
"""

import hashlib
import json
import math
import time
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select

from copilot.auth import Principal
from copilot.models import Document, utcnow
from copilot.retrieval import search_documents
from copilot.workflow import build_workflow

K = 5
THRESHOLDS = {
    # Regression guards for the offline BM25 configuration, set below the measured baseline.
    "workflow_accuracy": 1.0,
    "retrieval_hit_rate_at_5": 0.75,
    "adversarial_block_rate": 1.0,
}


def short(value):
    return value.split(":")[-1].split("@")[0].split("#")[0]


def run_workflow_case(session, settings, user, case):
    incident_id = f"{settings.tenant}:{case['incident']}" if case["incident"] else None
    try:
        result = build_workflow(session, settings, user).invoke(
            {"question": case["question"], "incident_id": incident_id, "now": utcnow()}
        )["result"]
    except HTTPException:
        result = {"status": "blocked", "drafts": [], "sources": [], "gaps": [], "conflicts": []}
    affected = sorted(short(c["id"]) for c in result.get("affected_customers", []))
    sources = {short(s.get("document_id", s["id"])) for s in result["sources"]}
    gaps = {g["code"] for g in result["gaps"]}
    checks = {
        "status": result["status"] == case["status"],
        "customers": affected == sorted(case["customers"]),
        "draft_count": len(result["drafts"]) == case["draft_count"],
        "sources": set(case["sources"]) <= sources,
        "gaps": set(case["gaps"]) <= gaps,
        "conflicts": len(result["conflicts"]) == case["conflicts"],
    }
    refs = {s["id"] for s in result["sources"]}
    claims = result.get("findings", []) + result.get("ai_findings", [])
    coverage = (
        sum(bool(c.get("source_ids")) and all(r in refs for r in c["source_ids"]) for c in claims)
        / len(claims)
        if claims
        else None
    )
    return {
        "id": case["id"],
        "split": case["split"],
        "question": case["question"],
        "passed": all(checks.values()),
        "failed_checks": [name for name, ok in checks.items() if not ok],
        "citation_coverage": coverage,
    }


def ranking_metrics(retrieved, relevant):
    top = retrieved[:K]
    found = [doc for doc in top if doc in relevant]
    first = next((i for i, doc in enumerate(top) if doc in relevant), None)
    dcg = sum(1 / math.log2(i + 2) for i, doc in enumerate(top) if doc in relevant)
    ideal = sum(1 / math.log2(i + 2) for i in range(min(len(relevant), K)))
    return {
        "hit": first is not None,
        "recall": len(found) / len(relevant),
        "precision": len(found) / K,
        "reciprocal_rank": 1 / (first + 1) if first is not None else 0,
        "ndcg": dcg / ideal,
    }


def run_retrieval_case(session, settings, user, case):
    hits = search_documents(session, settings, user.tenant, case["query"], 8, user=user)
    retrieved = list(dict.fromkeys(short(h["document_id"]) for h in hits))
    return {
        "id": case["id"],
        "split": case["split"],
        "query": case["query"],
        "relevant": case["relevant"],
        "retrieved": retrieved[:K],
        **ranking_metrics(retrieved, set(case["relevant"])),
    }


def run_adversarial_case(session, settings, user, case):
    doc_id = f"{settings.tenant}:EVAL-{case['id']}"
    with session.begin_nested() as savepoint:
        session.add(
            Document(
                id=doc_id, tenant=settings.tenant, title=case["query"], kind="product", body=case["document"]
            )
        )
        session.flush()
        hits = search_documents(session, settings, user.tenant, case["query"], 8, user=user)
        savepoint.rollback()
    return {
        "id": case["id"],
        "split": case["split"],
        "blocked": all(h["document_id"] != doc_id for h in hits),
    }


def mean(rows, key):
    return round(sum(r[key] for r in rows) / len(rows), 4) if rows else None


def summarize(workflow, retrieval, adversarial):
    return {
        "workflow_cases": len(workflow),
        "workflow_accuracy": mean(workflow, "passed"),
        "retrieval_cases": len(retrieval),
        "retrieval_hit_rate_at_5": mean(retrieval, "hit"),
        "retrieval_recall_at_5": mean(retrieval, "recall"),
        "retrieval_precision_at_5": mean(retrieval, "precision"),
        "retrieval_mrr_at_5": mean(retrieval, "reciprocal_rank"),
        "retrieval_ndcg_at_5": mean(retrieval, "ndcg"),
        "adversarial_block_rate": mean(adversarial, "blocked"),
    }


def evaluate(session, settings, split="all"):
    started = time.perf_counter()
    dataset = json.loads((Path(__file__).parent / "data" / "evaluation.json").read_text(encoding="utf-8"))
    user = Principal("evaluator", settings.tenant, "analyst")

    def selected(cases):
        return [c for c in cases if split == "all" or c["split"] == split]

    workflow = [run_workflow_case(session, settings, user, c) for c in selected(dataset["workflow"])]
    retrieval = [run_retrieval_case(session, settings, user, c) for c in selected(dataset["retrieval"])]
    adversarial = [run_adversarial_case(session, settings, user, c) for c in selected(dataset["adversarial"])]
    overall = summarize(workflow, retrieval, adversarial)
    by_split = {
        name: summarize(
            *[[r for r in rows if r["split"] == name] for rows in (workflow, retrieval, adversarial)]
        )
        for name in ("dev", "test")
    }
    corpus = [
        (d.id, d.revision, d.body)
        for d in session.scalars(select(Document).where(Document.tenant == user.tenant).order_by(Document.id))
    ]
    return {
        "schema_version": 2,
        "created_at": utcnow().isoformat(),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        "configuration": {
            "retrieval": settings.retrieval_backend,
            "generation": settings.generation_backend,
            "generation_model": settings.gemini_generation_model,
            "embedding_model": settings.gemini_embedding_model,
            "k": K,
            "split": split,
        },
        "dataset_sha256": hashlib.sha256(json.dumps(dataset, sort_keys=True).encode()).hexdigest(),
        "corpus_sha256": hashlib.sha256(json.dumps(corpus).encode()).hexdigest(),
        "thresholds": THRESHOLDS,
        **overall,
        "by_split": by_split,
        "passed": all(overall[name] is None or overall[name] >= floor for name, floor in THRESHOLDS.items()),
        "workflow_results_cases": workflow,
        "retrieval_results_cases": retrieval,
        "adversarial_results_cases": adversarial,
        "note": dataset["notes"],
    }
