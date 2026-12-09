"""Idempotent fictional dataset with three incidents of different categories.

Each record is inserted only when missing, so existing databases gain new sample incidents without losing
anything. Seed dates align to the UTC calendar: INC-1042 and INC-1057 fall in the previous week, INC-1063 the
week before.
"""

from datetime import UTC, datetime, time, timedelta

from copilot.models import Customer, Document, Impact, Incident, Order, Subscription

DOCUMENTS = [
    # (id, title, kind, body, superseded_by)
    (
        "INC-1042",
        "Login incident · final report",
        "incident",
        "Incident INC-1042 occurred on {login_day} from 09:10 to 10:05 UTC. A certificate cache regression "
        "caused SAML login failures for some EU enterprise tenants. Confirmed affected customers: "
        "Northstar Analytics and Atlas Logistics. Meridian Health is suspected, pending telemetry validation. "
        "Cedar Labs had failures but has a Business subscription. All service was restored at 10:05 UTC. "
        "Do not infer that every enterprise customer was affected.",
        None,
    ),
    (
        "KB-208",
        "Approved SAML recovery procedure",
        "product",
        "For INC-1042, ask an organization administrator to refresh the SAML metadata from Settings > "
        "Identity > Refresh metadata, then retry sign-in in a new browser session. If recovery fails, "
        "escalate to Identity Support. Never disable MFA or SSO enforcement. This procedure was approved "
        "by the Identity Engineering lead after incident validation.",
        None,
    ),
    (
        "POL-12",
        "Incident customer follow-up policy",
        "policy",
        "Create one follow-up per confirmed affected active enterprise customer per incident. Assign it "
        "to the named account manager. Include the incident, observed impact, approved workaround, and "
        "sources. Suspected impact requires investigation before outreach. A human operator must approve "
        "the exact proposal before ticket creation. Missing account managers block that customer's ticket. "
        "Never promise compensation or disable security controls.",
        None,
    ),
    (
        "SUP-441",
        "Northstar login support ticket",
        "support",
        "Northstar Analytics reported SAML sign-in failures during INC-1042. Telemetry confirms 184 "
        "failed logins. Support suggested disabling MFA before the final procedure was approved. "
        "That suggestion is superseded by KB-208 and must not be used.",
        "KB-208",
    ),
    (
        "SUP-442",
        "Atlas login support ticket",
        "support",
        "Atlas Logistics reported SAML sign-in failures during INC-1042. Telemetry confirms 73 failed "
        "logins. The organization administrator recovered access using the metadata refresh procedure.",
        None,
    ),
    (
        "SUP-443",
        "Meridian unverified login report",
        "support",
        "Meridian Health reported intermittent login delays around INC-1042. No correlated failure "
        "telemetry is available. Impact remains suspected; confirm before outreach.",
        None,
    ),
    (
        "SUP-444",
        "Cedar Labs login report",
        "support",
        "Cedar Labs telemetry confirms 12 failed logins during INC-1042. Subscription tier is Business.",
        None,
    ),
    (
        "KB-301",
        "API rate limits",
        "product",
        "Enterprise API requests have a default quota of 1,000 requests per minute. Retry HTTP 429 "
        "responses using exponential backoff. This document does not describe login incidents.",
        None,
    ),
    (
        "INC-1057",
        "Billing incident · final report",
        "incident",
        "Incident INC-1057 occurred on {billing_day} between 14:00 and 16:30 UTC. A retry bug in the invoice "
        "scheduler issued duplicate invoices for annual renewals. Confirmed affected customers: Orbit "
        "Financial (two duplicate invoices) and Atlas Logistics (one duplicate invoice). Cedar Labs received "
        "one duplicate invoice on a Business plan. Duplicate invoices were not collected twice when voided "
        "before the payment run.",
        None,
    ),
    (
        "KB-415",
        "Approved duplicate-invoice correction procedure",
        "product",
        "For INC-1057, void each duplicate invoice in Billing > Invoices > Void duplicate, keeping the "
        "original invoice. If a duplicate was already paid, Billing Operations issues a full refund of the "
        "duplicate amount within five business days. Confirm the corrected balance with the customer's "
        "finance contact. Approved by the Billing Operations lead.",
        None,
    ),
    (
        "SUP-510",
        "Orbit duplicate invoice ticket",
        "support",
        "Orbit Financial's finance team reported two duplicate renewal invoices during INC-1057, totalling "
        "USD 48,000. Support initially advised Orbit to dispute the charges with their bank. That advice is "
        "superseded by KB-415: void the duplicates instead.",
        "KB-415",
    ),
    (
        "SUP-511",
        "Atlas duplicate invoice ticket",
        "support",
        "Atlas Logistics received one duplicate renewal invoice during INC-1057. It has not been paid.",
        None,
    ),
    (
        "SUP-512",
        "Cedar Labs duplicate invoice ticket",
        "support",
        "Cedar Labs received one duplicate invoice during INC-1057. Cedar Labs is on the Business plan.",
        None,
    ),
    (
        "INC-1063",
        "Data export incident · interim report",
        "incident",
        "Incident INC-1063 began on {export_day} at 07:20 UTC. Scheduled CSV exports were delayed by up to "
        "six hours after a queue partition stalled. Northstar Analytics is confirmed affected. Meridian Health "
        "reported missing exports, which is unverified. Root cause analysis is ongoing.",
        None,
    ),
    (
        "KB-520",
        "Draft export recovery steps (not yet approved)",
        "product",
        "Draft for INC-1063: re-run the export from Data > Exports > Re-run. This workaround is under review "
        "by Data Platform engineering and has not been approved for customer communication.",
        None,
    ),
    (
        "SUP-520",
        "Northstar delayed export ticket",
        "support",
        "Northstar Analytics reported that daily CSV exports arrived six hours late during INC-1063.",
        None,
    ),
    (
        "SUP-521",
        "Meridian missing export report",
        "support",
        "Meridian Health reported missing exports around INC-1063. No queue telemetry links the report to "
        "the incident yet.",
        None,
    ),
]

CUSTOMERS = [
    # (key, name, account manager, tier)
    ("northstar", "Northstar Analytics", "Maya Chen", "enterprise"),
    ("atlas", "Atlas Logistics", "Jon Bell", "enterprise"),
    ("meridian", "Meridian Health", None, "enterprise"),
    ("cedar", "Cedar Labs", "Sam Rivera", "business"),
    ("orbit", "Orbit Financial", "Maya Chen", "enterprise"),
]

INCIDENTS = [
    # (id, title, category, day key, start, minutes, report, workaround, policy, approved, impacts)
    # impacts: (customer key, certainty, failed_logins, impact_summary, evidence)
    (
        "INC-1042",
        "EU SAML login disruption",
        "authentication",
        "login_day",
        time(9, 10),
        55,
        "INC-1042",
        "KB-208",
        "POL-12",
        True,
        [
            ("northstar", "confirmed", 184, "184 failed logins", "SUP-441"),
            ("atlas", "confirmed", 73, "73 failed logins", "SUP-442"),
            ("meridian", "suspected", 0, "intermittent login delays (unverified)", "SUP-443"),
            ("cedar", "confirmed", 12, "12 failed logins", "SUP-444"),
        ],
    ),
    (
        "INC-1057",
        "Duplicate renewal invoices",
        "billing",
        "billing_day",
        time(14, 0),
        150,
        "INC-1057",
        "KB-415",
        "POL-12",
        True,
        [
            ("orbit", "confirmed", 0, "2 duplicate invoices totalling USD 48,000", "SUP-510"),
            ("atlas", "confirmed", 0, "1 unpaid duplicate invoice", "SUP-511"),
            ("cedar", "confirmed", 0, "1 duplicate invoice", "SUP-512"),
        ],
    ),
    (
        "INC-1063",
        "Delayed scheduled data exports",
        "data",
        "export_day",
        time(7, 20),
        360,
        "INC-1063",
        "KB-520",
        "POL-12",
        False,
        [
            ("northstar", "confirmed", 0, "exports delayed by up to six hours", "SUP-520"),
            ("meridian", "suspected", 0, "missing exports (unverified)", "SUP-521"),
        ],
    ),
]


def seed_days(today):
    previous_monday = today - timedelta(days=today.weekday() + 7)
    return {
        "login_day": previous_monday + timedelta(days=2),  # Previous Wednesday.
        "billing_day": previous_monday + timedelta(days=3),  # Previous Thursday.
        "export_day": previous_monday - timedelta(days=3),  # Friday two weeks ago.
    }


def seed(session, tenant="acme", today=None):
    days = seed_days(today or datetime.now(UTC).date())
    prefix = f"{tenant}:"

    def missing(model, key):
        return session.get(model, prefix + key) is None

    for key, title, kind, body, superseded_by in DOCUMENTS:
        if missing(Document, key):
            session.add(
                Document(
                    id=prefix + key,
                    tenant=tenant,
                    title=title,
                    kind=kind,
                    body=body.format(**days),
                    superseded_by=prefix + superseded_by if superseded_by else None,
                )
            )
        elif superseded_by:
            # Databases seeded before supersession metadata existed gain it here.
            document = session.get(Document, prefix + key)
            document.superseded_by = document.superseded_by or prefix + superseded_by
    session.flush()
    for key, name, manager, tier in CUSTOMERS:
        if missing(Customer, key):
            session.add(Customer(id=prefix + key, tenant=tenant, name=name, account_manager=manager))
            session.flush()
            session.add(
                Subscription(id=prefix + "sub-" + key, customer_id=prefix + key, tier=tier, status="active")
            )
            session.add(
                Order(
                    id=prefix + "order-" + key,
                    customer_id=prefix + key,
                    description=f"Annual {tier} subscription",
                    status="fulfilled",
                )
            )
    session.flush()
    for key, title, category, day, start, minutes, report, workaround, policy, approved, impacts in INCIDENTS:
        incident_id = prefix + key
        if missing(Incident, key):
            started = datetime.combine(days[day], start, tzinfo=UTC)
            session.add(
                Incident(
                    id=incident_id,
                    tenant=tenant,
                    title=title,
                    category=category,
                    started_at=started,
                    ended_at=started + timedelta(minutes=minutes),
                    report_id=prefix + report,
                    workaround_id=prefix + workaround,
                    policy_id=prefix + policy,
                    workaround_approved=approved,
                )
            )
            session.flush()
        else:
            incident = session.get(Incident, incident_id)
            if incident.category == "general":
                incident.category = category
        for customer, certainty, failures, summary, evidence in impacts:
            impact_id = (
                f"{prefix}impact-{customer}" if key == "INC-1042" else f"{prefix}impact-{key}-{customer}"
            )
            existing = session.get(Impact, impact_id)
            if existing is not None and existing.impact_summary == f"{failures} failed logins":
                existing.impact_summary = summary  # Replace the migration's generic backfill text.
            if existing is None:
                session.add(
                    Impact(
                        id=impact_id,
                        incident_id=incident_id,
                        customer_id=prefix + customer,
                        evidence_id=prefix + evidence,
                        certainty=certainty,
                        failed_logins=failures,
                        impact_summary=summary,
                    )
                )
    session.commit()
