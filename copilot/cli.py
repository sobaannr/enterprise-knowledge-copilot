import argparse
import json
from datetime import timedelta
from pathlib import Path

from copilot.config import get_settings
from copilot.db import make_database, migrate

KINDS = ["product", "support", "incident", "policy"]


def build_parser():
    parser = argparse.ArgumentParser(description="Manage the Waypoint copilot")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="Apply database migrations")
    commands.add_parser("seed", help="Insert any missing fictional sample data")
    commands.add_parser("index", help="Warm the embedding cache for authorized documents")

    evaluation = commands.add_parser("evaluate", help="Run the regression evaluation")
    evaluation.add_argument("--offline", action="store_true", help="BM25 + extractive mode; no API calls")
    evaluation.add_argument("--split", choices=["dev", "test", "all"], default="all")
    evaluation.add_argument("--output", default="reports/evaluation.json")

    access = commands.add_parser("access", help="Set the roles allowed to read a document")
    access.add_argument("document_id")
    access.add_argument("--roles", nargs="*", choices=["operator", "analyst"], default=[])

    doctor = commands.add_parser("doctor", help="Check configuration and connectivity")
    doctor.add_argument("--live", action="store_true", help="Make two small Gemini requests")

    ingest = commands.add_parser("ingest", help="Ingest a .txt, .md or .pdf file")
    ingest.add_argument("path")
    ingest.add_argument("--id", help="Stable document ID, e.g. PM-1042 (default derives from the path)")
    ingest.add_argument("--title")
    ingest.add_argument("--kind", choices=KINDS, default="product")
    ingest.add_argument("--ocr", action="store_true")

    user = commands.add_parser("user", help="Manage individual identities")
    user_commands = user.add_subparsers(dest="user_command", required=True)
    add = user_commands.add_parser("add", help="Create a user and print its token once")
    add.add_argument("name")
    add.add_argument("--role", choices=["operator", "analyst"], required=True)
    user_commands.add_parser("list")
    disable = user_commands.add_parser("disable")
    disable.add_argument("name")

    incident = commands.add_parser("incident", help="Link documents to an incident or approve its workaround")
    incident.add_argument("incident_id", help="e.g. INC-1063")
    incident.add_argument("--report")
    incident.add_argument("--workaround")
    incident.add_argument("--policy")
    incident.add_argument("--category")
    approval = incident.add_mutually_exclusive_group()
    approval.add_argument("--approve-workaround", action="store_true")
    approval.add_argument("--unapprove-workaround", action="store_true")

    supersede = commands.add_parser("supersede", help="Mark a document's guidance as superseded")
    supersede.add_argument("document_id")
    supersede.add_argument("--by", help="Superseding document ID; omit to clear")

    prune = commands.add_parser("prune", help="Apply retention to telemetry, conversations and caches")
    prune.add_argument("--metrics-days", type=int, default=30)
    prune.add_argument("--conversation-days", type=int, default=90)
    prune.add_argument("--query-embedding-days", type=int, default=30)
    return parser


def qualify(settings, value):
    return value if value is None or value.startswith(f"{settings.tenant}:") else f"{settings.tenant}:{value}"


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = get_settings()
    if args.command == "evaluate" and args.offline:
        settings = settings.model_copy(
            update={"retrieval_backend": "local", "generation_backend": "extractive"}
        )
    engine, sessions = make_database(settings.database_url)
    migrate(engine)
    try:
        with sessions() as session:
            run(parser, args, settings, session)
    finally:
        engine.dispose()


def run(parser, args, settings, session):
    from copilot.models import Document, DocumentAccess, Incident

    if args.command == "migrate":
        print("Database schema is up to date.")
    elif args.command == "access":
        doc = session.get(Document, qualify(settings, args.document_id))
        if not doc or doc.tenant != settings.tenant:
            parser.error("Document not found in configured tenant")
        rule = session.get(DocumentAccess, doc.id)
        if rule:
            rule.allowed_roles = args.roles
        else:
            session.add(DocumentAccess(document_id=doc.id, allowed_roles=args.roles))
        session.commit()
        print("Document role access updated.")
    elif args.command == "doctor":
        doctor(session, settings, args.live)
    elif args.command == "seed":
        from copilot.seed import seed

        seed(session, settings.tenant)
        print("Fictional company data is ready.")
    elif args.command == "index":
        from copilot.retrieval import index_documents

        print(f"Indexed {index_documents(session, settings)} chunks.")
    elif args.command == "ingest":
        from copilot.ingestion import ingest

        result = ingest(session, args.path, settings.tenant, args.title, args.kind, args.ocr, args.id)
        print(json.dumps(result))
    elif args.command == "user":
        manage_users(parser, args, settings, session)
    elif args.command == "incident":
        incident = session.get(Incident, qualify(settings, args.incident_id))
        if not incident or incident.tenant != settings.tenant:
            parser.error("Incident not found in configured tenant")
        for field in ["report", "workaround", "policy"]:
            value = qualify(settings, getattr(args, field))
            if value is None:
                continue
            if session.get(Document, value) is None:
                parser.error(f"Document {value} not found")
            setattr(incident, f"{field}_id", value)
        if args.category:
            incident.category = args.category
        if args.approve_workaround or args.unapprove_workaround:
            incident.workaround_approved = args.approve_workaround
        session.commit()
        print(f"{incident.id} updated. Pending proposals for it will need a fresh analysis.")
    elif args.command == "supersede":
        doc = session.get(Document, qualify(settings, args.document_id))
        target = qualify(settings, args.by)
        if not doc or doc.tenant != settings.tenant or (target and session.get(Document, target) is None):
            parser.error("Document not found in configured tenant")
        doc.superseded_by = target
        session.commit()
        print(f"{doc.id} guidance {'superseded by ' + target if target else 'is current'}.")
    elif args.command == "prune":
        print(json.dumps(prune(session, settings, args)))
    elif args.command == "evaluate":
        from copilot.evaluation import evaluate

        report = evaluate(session, settings, split=args.split)
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps({k: v for k, v in report.items() if not k.endswith("_cases")}, indent=2))
        print(f"Report saved: {output.resolve()}")
        if not report["passed"]:
            raise SystemExit(1)


def doctor(session, settings, live):
    from sqlalchemy import text

    from copilot.gemini import Gemini, GeminiError, Rewrite

    session.execute(text("SELECT 1"))
    configured = bool(settings.gemini_api_key.get_secret_value().strip())
    print("Database: connected, migrations applied")
    print(f"Retrieval: {settings.retrieval_backend}; generation: {settings.generation_backend}")
    print(f"Gemini key: {'configured (hidden)' if configured else 'MISSING - fill GEMINI_API_KEY in .env'}")
    print(
        f"Models: {settings.gemini_generation_model} (fallbacks: {', '.join(settings.fallback_models()) or 'none'})"
        f", {settings.gemini_embedding_model}"
    )
    if live:
        from copilot.monitoring import active

        trace = {"provider_calls": []}
        token = active.set(trace)
        try:
            provider = Gemini(settings)
            provider.generate("Return query = 'connection check'.", {}, Rewrite)
            provider.embed(["Connection check"], "RETRIEVAL_QUERY")
            used = [c["model"] for c in trace["provider_calls"] if c["method"] == "generateContent"]
            print(f"Live generation ({', '.join(used)}) and embedding checks passed.")
            for fallback in trace.get("model_fallbacks", []):
                print(f"Note: {fallback['from']} was unavailable; {fallback['to']} answered instead.")
        except GeminiError as exc:
            print(str(exc))
            raise SystemExit(1) from None
        finally:
            active.reset(token)


def manage_users(parser, args, settings, session):
    from sqlalchemy import select

    from copilot.auth import create_user
    from copilot.models import User

    if args.user_command == "add":
        try:
            token = create_user(session, settings.tenant, args.name, args.role)
        except ValueError as exc:
            parser.error(str(exc))
        print(f"Created {args.role} {args.name}. Token (shown once, store it securely):\n{token}")
    elif args.user_command == "list":
        for user in session.scalars(select(User).where(User.tenant == settings.tenant).order_by(User.name)):
            print(f"{user.name}\t{user.role}\t{'disabled' if user.disabled else 'active'}")
    elif args.user_command == "disable":
        user = session.scalar(select(User).where(User.tenant == settings.tenant, User.name == args.name))
        if not user:
            parser.error("User not found")
        user.disabled = True
        session.commit()
        print(f"Disabled {args.name}.")


def prune(session, settings, args):
    """Retention: old metrics and conversations, old query embeddings, and unused document embeddings."""
    from sqlalchemy import delete, select

    from copilot.gemini_retrieval import cache_key
    from copilot.models import (
        Conversation,
        ConversationTurn,
        Document,
        EmbeddingCache,
        OperationMetric,
        utcnow,
    )
    from copilot.retrieval import chunk_text

    now = utcnow()
    removed = {}
    removed["metrics"] = session.execute(
        delete(OperationMetric).where(
            OperationMetric.tenant == settings.tenant,
            OperationMetric.created_at < now - timedelta(days=args.metrics_days),
        )
    ).rowcount
    # A conversation expires after its last activity, so a long-running thread is not cut off mid-use.
    cutoff = now - timedelta(days=args.conversation_days)
    recent = select(ConversationTurn.conversation_id).where(ConversationTurn.created_at >= cutoff)
    old = select(Conversation.id).where(
        Conversation.tenant == settings.tenant,
        Conversation.created_at < cutoff,
        Conversation.id.not_in(recent),
    )
    removed["conversation_turns"] = session.execute(
        delete(ConversationTurn).where(ConversationTurn.conversation_id.in_(old))
    ).rowcount
    removed["conversations"] = session.execute(
        delete(Conversation).where(Conversation.id.in_(old.scalar_subquery()))
    ).rowcount
    removed["query_embeddings"] = session.execute(
        delete(EmbeddingCache).where(
            EmbeddingCache.tenant == settings.tenant,
            EmbeddingCache.task == "RETRIEVAL_QUERY",
            EmbeddingCache.created_at < now - timedelta(days=args.query_embedding_days),
        )
    ).rowcount
    current = {
        cache_key(settings, settings.tenant, text, "RETRIEVAL_DOCUMENT")
        for doc in session.scalars(select(Document).where(Document.tenant == settings.tenant))
        for text in chunk_text(doc.body)
    }
    stale = [
        row.id
        for row in session.scalars(
            select(EmbeddingCache).where(
                EmbeddingCache.tenant == settings.tenant, EmbeddingCache.task == "RETRIEVAL_DOCUMENT"
            )
        )
        if row.id not in current
    ]
    for offset in range(0, len(stale), 500):
        session.execute(delete(EmbeddingCache).where(EmbeddingCache.id.in_(stale[offset : offset + 500])))
    removed["document_embeddings"] = len(stale)
    session.commit()
    return removed


if __name__ == "__main__":
    main()
