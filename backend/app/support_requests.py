"""Compatibility shim for retired CR-001 helpers."""

from fastapi import HTTPException

from app.content_auth import session


def authorize_content(c, user, task_id=None, request_id=None, scope=None, audit=False):
    """Tombstone for callers of the removed grant helper; no owner fallback."""
    session(c, user)
    raise HTTPException(410, "Support authorization retired")
