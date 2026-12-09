"""Permission filtering, deterministic chunking and local BM25. Gemini dense retrieval lives beside it."""

import math
import re
from collections import Counter
from functools import lru_cache

from sqlalchemy import select

from copilot.chunking import expand_parents, parent_metadata
from copilot.models import Document, DocumentAccess
from copilot.query import decompose_question
from copilot.security import injection_signals

# Bounded, explicit domain synonyms for the offline lexical route. Gemini mode rewrites with the model.
SYNONYMS = {
    "login": "sign-in SSO SAML authentication",
    "signin": "login SSO SAML authentication",
    "sso": "SAML login authentication",
    "invoice": "billing charge renewal payment",
    "billing": "invoice charge payment",
    "charged": "invoice billing duplicate",
    "export": "data export CSV download",
    "exports": "data export CSV download",
}


def tokens(text):
    return re.findall(r"[a-z0-9]+", text.lower())


@lru_cache(maxsize=8192)
def _chunks(text, size, overlap):
    words = text.split()
    return tuple(" ".join(words[i : i + size]) for i in range(0, len(words), size - overlap))


def chunk_text(text, size=180, overlap=35):
    if size < 1 or overlap < 0 or overlap >= size:
        raise ValueError("Require 0 <= overlap < size")
    return list(_chunks(text, size, overlap))


def rewrite(query):
    """Append synonyms for known terms. A bounded expansion, not a model rewrite."""
    terms = tokens(query)
    extra = [SYNONYMS[t] for t in dict.fromkeys(terms) if t in SYNONYMS]
    return " ".join([query] + extra)


def visible_documents(session, tenant, user=None, kinds=None, document_ids=None, min_revision=None):
    query = select(Document).where(Document.tenant == tenant)
    if kinds:
        query = query.where(Document.kind.in_(kinds))
    if document_ids:
        query = query.where(Document.id.in_(document_ids))
    if min_revision is not None:
        query = query.where(Document.revision >= min_revision)
    documents = list(session.scalars(query))
    roles = {
        row.document_id: row.allowed_roles
        for row in session.scalars(
            select(DocumentAccess).where(DocumentAccess.document_id.in_([d.id for d in documents]))
        )
    }
    role = user.role if user else "analyst"
    return [
        d
        for d in documents
        if not quarantined(f"{d.title}\n{d.body}")
        and (role in roles[d.id] if d.id in roles else d.visibility == "internal")
    ]


@lru_cache(maxsize=8192)
def quarantined(text):
    """Memoised per document title + body: the scan runs once per content version, not once per request."""
    return bool(injection_signals(text))


def hit(doc, index, text, score):
    return {
        **parent_metadata(doc, index),
        "document_id": doc.id,
        "chunk_id": f"{doc.id}#{index}",
        "title": doc.title,
        "kind": doc.kind,
        "revision": doc.revision,
        "superseded_by": getattr(doc, "superseded_by", None),
        "excerpt": text,
        "score": round(float(score), 6),
    }


class LexicalIndex:
    """BM25 over child chunks, built once per request and reused for every subquery."""

    def __init__(self, documents):
        self.chunks = [(d, i, text) for d in documents for i, text in enumerate(chunk_text(d.body))]
        self.counts = [Counter(tokens(text)) for _, _, text in self.chunks]
        self.lengths = [sum(c.values()) for c in self.counts]
        self.average = sum(self.lengths) / len(self.lengths) if self.lengths else 0
        self.frequency = Counter(term for c in self.counts for term in c)

    def search(self, query, limit):
        if not self.chunks:
            return []
        total = len(self.chunks)
        ranked = []
        terms = set(tokens(query))
        for (doc, index, text), counts, length in zip(self.chunks, self.counts, self.lengths, strict=True):
            score = 0.0
            for term in terms:
                tf = counts[term]
                if not tf:
                    continue
                df = self.frequency[term]
                idf = math.log(1 + (total - df + 0.5) / (df + 0.5))
                score += idf * (tf * 2.5) / (tf + 1.5 * (0.25 + 0.75 * length / self.average))
            if score > 0:
                ranked.append(hit(doc, index, text, score))
        return sorted(ranked, key=lambda h: (-h["score"], h["chunk_id"]))[:limit]


def local_search(documents, query, limit):
    return LexicalIndex(documents).search(query, limit)


def fuse(ranked_lists):
    """Reciprocal rank fusion with the conventional constant 60."""
    fused, rows = {}, {}
    for ranked in ranked_lists:
        for rank, row in enumerate(ranked, 1):
            rows.setdefault(row["chunk_id"], row)
            fused[row["chunk_id"]] = fused.get(row["chunk_id"], 0) + 1 / (60 + rank)
    return [{**rows[key], "score": score} for key, score in sorted(fused.items(), key=lambda p: -p[1])]


def index_documents(session, settings):
    documents = visible_documents(session, settings.tenant)
    if settings.retrieval_backend == "gemini":
        from copilot.gemini_retrieval import index_gemini

        return index_gemini(session, settings, documents, settings.tenant)
    return sum(len(chunk_text(d.body)) for d in documents)


def search_documents(session, settings, tenant, query, limit=8, user=None, filters=None, subqueries=None):
    documents = visible_documents(session, tenant, user, **(filters or {}))
    subqueries = subqueries or decompose_question(query)
    if settings.retrieval_backend == "gemini":
        from copilot.gemini_retrieval import gemini_search

        return expand_parents(
            gemini_search(session, settings, documents, tenant, query, 30, subqueries), limit
        )
    lexical = LexicalIndex(documents)
    queries = list(dict.fromkeys([rewrite(query)] + [rewrite(q) for q in subqueries]))
    return expand_parents(fuse([lexical.search(q, 30) for q in queries]), limit)
