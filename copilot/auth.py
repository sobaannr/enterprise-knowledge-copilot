"""Bearer-token identities: individual users (hashed tokens in SQL) and optional shared dev role tokens."""

import hashlib
import secrets
from dataclasses import dataclass
from secrets import compare_digest

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from copilot.models import User

bearer = HTTPBearer(auto_error=False)
ROLES = ("operator", "analyst")


@dataclass(frozen=True)
class Principal:
    actor: str
    tenant: str
    role: str


def token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def create_user(session, tenant, name, role):
    """Create an individual identity and return its bearer token. Only the digest is stored."""
    if role not in ROLES:
        raise ValueError(f"Role must be one of {', '.join(ROLES)}")
    if session.scalar(select(User).where(User.tenant == tenant, User.name == name)):
        raise ValueError(f"User {name} already exists")
    token = "wp_" + secrets.token_urlsafe(32)
    session.add(User(tenant=tenant, name=name, role=role, token_sha256=token_digest(token)))
    session.commit()
    return token


def authenticate(sessions, settings, token):
    with sessions() as session:
        user = session.scalar(select(User).where(User.token_sha256 == token_digest(token)))
        if user is not None:
            if user.disabled:
                return None
            return Principal(f"user:{user.name}", user.tenant, user.role)
    if settings.shared_tokens:
        if compare_digest(token, settings.admin_token):
            return Principal("local-operator", settings.tenant, "operator")
        if compare_digest(token, settings.reader_token):
            return Principal("local-analyst", settings.tenant, "analyst")
    return None


def principal(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
    if not credentials:
        raise HTTPException(401, "Bearer token required", headers={"WWW-Authenticate": "Bearer"})
    user = authenticate(request.app.state.sessions, request.app.state.settings, credentials.credentials)
    if user is None:
        raise HTTPException(401, "Invalid token", headers={"WWW-Authenticate": "Bearer"})
    request.state.actor = user.actor
    return user


def operator(user: Principal = Depends(principal)):
    if user.role != "operator":
        raise HTTPException(403, "Operator role required to approve or reject actions")
    return user
