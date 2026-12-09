"""Bounded decomposition; rewriting is separately handled by the configured retriever."""

import re


def decompose_question(question, incident=None):
    """Incident questions get three fixed information needs built from the incident's own title."""
    if incident:
        label = f"{incident['id'].split(':')[-1]} {incident['title']}"
        return [
            f"{label} confirmed and suspected customer impact",
            f"{label} approved workaround recovery procedure",
            f"{label} customer follow-up policy account manager approval",
        ]
    parts = re.split(
        r"[?;]+|,\s*(?=(?:what|which|how|can)\b)|\band\s+(?=(?:what|which|how|can)\b)", question, flags=re.I
    )
    parts = list(dict.fromkeys(p.strip(" ,.") for p in parts if len(p.strip()) >= 5))
    return (parts or [question])[:3]
