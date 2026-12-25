"""Fixed roles. This table is the single source for who may do what."""

from enum import StrEnum


class Perm(StrEnum):
    ACCOUNT = "account"  # any signed-in user, own account only
    CHAT = "chat"  # customer actions on their own conversations
    CONVERSATIONS_VIEW = "conversations.view"  # customers: own; staff: their workspaces
    CONVERSATIONS_HANDLE = "conversations.handle"
    TICKETS_VIEW = "tickets.view"
    TICKETS_MANAGE = "tickets.manage"
    KNOWLEDGE_VIEW = "knowledge.view"
    KNOWLEDGE_MANAGE = "knowledge.manage"
    APPROVALS_DECIDE = "approvals.decide"
    APPROVALS_DECIDE_ANY = "approvals.decide_any"
    WORK_ASSIGN = "work.assign"
    ANALYTICS_VIEW = "analytics.view"
    WORKSPACES_VIEW = "workspaces.view"
    ORG_MANAGE = "org.manage"
    AUDIT_VIEW = "audit.view"


_AGENT = {
    Perm.ACCOUNT,
    Perm.CONVERSATIONS_VIEW,
    Perm.CONVERSATIONS_HANDLE,
    Perm.TICKETS_VIEW,
    Perm.TICKETS_MANAGE,
    Perm.KNOWLEDGE_VIEW,
    Perm.WORKSPACES_VIEW,
}
_LEAD = {Perm.KNOWLEDGE_MANAGE, Perm.WORK_ASSIGN, Perm.ANALYTICS_VIEW}

ROLE_PERMISSIONS: dict[str, frozenset[Perm]] = {
    "customer": frozenset({Perm.ACCOUNT, Perm.CHAT, Perm.CONVERSATIONS_VIEW, Perm.TICKETS_VIEW}),
    "agent": frozenset(_AGENT | {Perm.APPROVALS_DECIDE}),
    "manager": frozenset(_AGENT | _LEAD | {Perm.APPROVALS_DECIDE, Perm.APPROVALS_DECIDE_ANY}),
    # Administrators set the refund limit, so they do not also approve refunds.
    "admin": frozenset(_AGENT | _LEAD | {Perm.ORG_MANAGE, Perm.AUDIT_VIEW}),
}
