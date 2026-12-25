"""Accounts, sessions and invitations."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from app.core.config import Settings
from app.core.db import Database, Db, Row
from app.core.errors import AppError, conflict, invalid, not_found, unauthenticated
from app.core.permissions import ROLE_PERMISSIONS, Perm
from app.core.security import (
    create_access_token,
    hash_password,
    new_tenant_token,
    sha256,
    tenant_of_token,
    verify_password,
)
from app.modules.audit import service as audit
from app.modules.identity.outbox import Outbox

AUDIENCE = "tenant"
STAFF_ROLES = ("agent", "manager", "admin")


@dataclass(frozen=True)
class Principal:
    user_id: UUID
    tenant_id: UUID
    role: str
    customer_id: UUID | None
    session_family: UUID
    display_name: str

    @property
    def permissions(self) -> frozenset[Perm]:
        return ROLE_PERMISSIONS[self.role]

    @property
    def is_staff(self) -> bool:
        return self.role != "customer"


@dataclass(frozen=True)
class Tokens:
    access: str
    expires_in: int
    refresh: str


def _login_failed() -> AppError:
    return AppError(401, "invalid_credentials", "Organization, email or password is incorrect")


def _bad_token() -> AppError:
    return invalid("invalid_token", "This link is invalid or has expired")


async def tenant_by_slug(db: Db, slug: str) -> Row | None:
    return await db.one("SELECT * FROM tenants WHERE slug = CAST(:s AS citext)", s=slug.lower())


class IdentityService:
    def __init__(self, database: Database, settings: Settings, outbox: Outbox) -> None:
        self.database, self.settings, self.outbox = database, settings, outbox

    # ------------------------------------------------------------ sessions
    async def _issue(self, db: Db, user_id: UUID, family: UUID, agent: str | None) -> Tokens:
        refresh = new_tenant_token(db.tenant_id)
        await db.insert(
            "sessions",
            user_id=user_id,
            family_id=family,
            token_hash=sha256(refresh),
            user_agent=(agent or "")[:200],
            expires_at=datetime.now(UTC) + timedelta(days=self.settings.refresh_token_days),
        )
        access, ttl = create_access_token(
            self.settings, user_id, AUDIENCE, tid=str(db.tenant_id), sid=str(family)
        )
        return Tokens(access, ttl, refresh)

    async def register(
        self, slug: str, organization: str, email: str, name: str, password: str, agent: str | None
    ) -> Tokens:
        password_hash = await hash_password(password)
        async with self.database.global_tx() as db:
            if await tenant_by_slug(db, slug):
                raise conflict("slug_taken", "This organization address is already in use")
            tenant_id = await db.val(
                "SELECT register_tenant(CAST(:s AS citext), :n)", s=slug.lower(), n=organization
            )
            await db.set_tenant(tenant_id)
            await db.run("INSERT INTO tenant_settings (tenant_id) VALUES (:t)", t=tenant_id)
            workspace = await db.insert("workspaces", name="Support")
            user = await db.insert(
                "users",
                email=email.lower(),
                display_name=name,
                password_hash=password_hash,
                role="admin",
            )
            await db.insert("workspace_members", workspace_id=workspace["id"], user_id=user["id"])
            await audit.record(
                db, "organization.registered", "tenant", tenant_id, actor_id=user["id"]
            )
            return await self._issue(db, user["id"], uuid4(), agent)

    async def login(self, slug: str, email: str, password: str, agent: str | None) -> Tokens:
        async with self.database.global_tx() as db:
            tenant = await tenant_by_slug(db, slug)
        user: Row | None = None
        if tenant:
            async with self.database.tenant_tx(tenant["id"]) as db:
                user = await db.one(
                    "SELECT * FROM users WHERE email = CAST(:e AS citext)", e=email.lower()
                )
        ok = await verify_password(user["password_hash"] if user else None, password)
        if not tenant:
            raise _login_failed()
        if not user or not ok or not user["is_active"] or tenant["status"] != "active":
            async with self.database.tenant_tx(tenant["id"]) as db:
                await audit.record(
                    db,
                    "auth.login",
                    "user",
                    user["id"] if user else None,
                    actor_type="system",
                    outcome="denied",
                )
            raise _login_failed()
        async with self.database.tenant_tx(tenant["id"]) as db:
            await db.run("UPDATE users SET last_login_at = now() WHERE id = :u", u=user["id"])
            await audit.record(db, "auth.login", "user", user["id"], actor_id=user["id"])
            return await self._issue(db, user["id"], uuid4(), agent)

    async def refresh(self, token: str, agent: str | None) -> Tokens:
        tenant_id = tenant_of_token(token)
        if tenant_id is None:
            raise unauthenticated()
        async with self.database.tenant_tx(tenant_id) as db:
            session = await db.one(
                """SELECT s.*, u.is_active, t.status AS tenant_status
                   FROM sessions s JOIN users u ON u.id = s.user_id
                   JOIN tenants t ON t.id = s.tenant_id
                   WHERE s.token_hash = :h FOR UPDATE OF s""",
                h=sha256(token),
            )
            if session is None:
                raise unauthenticated()
            reused = session["used_at"] is not None and session["revoked_at"] is None
            if reused:
                await self.revoke_family(db, session["family_id"])
                await audit.record(
                    db,
                    "auth.refresh_reuse",
                    "session",
                    session["family_id"],
                    actor_type="system",
                    outcome="denied",
                )
            elif (
                session["revoked_at"] is None
                and session["expires_at"] > datetime.now(UTC)
                and session["is_active"]
                and session["tenant_status"] == "active"
            ):
                await db.run("UPDATE sessions SET used_at = now() WHERE id = :i", i=session["id"])
                return await self._issue(db, session["user_id"], session["family_id"], agent)
        # Raised outside the transaction, so that the revocation above is kept.
        raise unauthenticated()

    @staticmethod
    async def revoke_family(db: Db, family: UUID) -> int:
        return await db.run(
            "UPDATE sessions SET revoked_at = now() WHERE family_id = :f AND revoked_at IS NULL",
            f=family,
        )

    @staticmethod
    async def revoke_user(db: Db, user_id: UUID) -> int:
        return await db.run(
            "UPDATE sessions SET revoked_at = now() WHERE user_id = :u AND revoked_at IS NULL",
            u=user_id,
        )

    async def logout(self, token: str) -> None:
        if tenant_id := tenant_of_token(token):
            async with self.database.tenant_tx(tenant_id) as db:
                family = await db.val(
                    "SELECT family_id FROM sessions WHERE token_hash = :h", h=sha256(token)
                )
                if family:
                    await self.revoke_family(db, family)

    @staticmethod
    async def principal(db: Db, claims: dict[str, Any]) -> Principal:
        """Read role and status on every request, so that changes apply immediately."""
        row = await db.one(
            """SELECT u.id, u.role, u.customer_id, u.display_name FROM users u
               JOIN tenants t ON t.id = u.tenant_id
               WHERE u.id = CAST(:u AS uuid) AND u.is_active AND t.status = 'active'
                 AND EXISTS (SELECT 1 FROM sessions s WHERE s.family_id = CAST(:f AS uuid)
                             AND s.user_id = u.id AND s.revoked_at IS NULL)""",
            u=claims["sub"],
            f=claims["sid"],
        )
        if row is None:
            raise unauthenticated()
        return Principal(
            row["id"],
            db.tenant_id,
            row["role"],
            row["customer_id"],
            UUID(claims["sid"]),
            row["display_name"],
        )

    # ------------------------------------------------------------ customer signup
    async def customer_signup(self, slug: str, email: str, name: str, password: str) -> None:
        """Gives no hint whether the address is known. The account is unusable until verified."""
        email = email.lower()
        password_hash = await hash_password(password)
        async with self.database.global_tx() as db:
            tenant = await tenant_by_slug(db, slug)
            if tenant is None or tenant["status"] != "active":
                return
            await db.set_tenant(tenant["id"])
            await db.run(
                """INSERT INTO customers (tenant_id, display_name, email)
                   VALUES (:t, :n, :e) ON CONFLICT (tenant_id, email) DO NOTHING""",
                t=tenant["id"],
                n=name,
                e=email,
            )
            customer_id = await db.val(
                "SELECT id FROM customers WHERE email = CAST(:e AS citext)", e=email
            )
            user = await db.one("SELECT * FROM users WHERE email = CAST(:e AS citext)", e=email)
            if user is None:
                user = await db.insert(
                    "users",
                    email=email,
                    display_name=name,
                    password_hash=password_hash,
                    role="customer",
                    customer_id=customer_id,
                    is_active=False,
                )
            else:
                verified = await db.val(
                    """SELECT EXISTS (SELECT 1 FROM email_verifications
                       WHERE user_id = :u AND used_at IS NOT NULL)""",
                    u=user["id"],
                )
                if user["role"] != "customer" or user["is_active"] or verified:
                    return
                # Unverified so far: the latest signup replaces the password and older links.
                await db.run(
                    "UPDATE users SET password_hash = :p, display_name = :n WHERE id = :u",
                    p=password_hash,
                    n=name,
                    u=user["id"],
                )
                await db.run("DELETE FROM email_verifications WHERE user_id = :u", u=user["id"])
            token = new_tenant_token(tenant["id"])
            await db.insert(
                "email_verifications",
                user_id=user["id"],
                token_hash=sha256(token),
                expires_at=datetime.now(UTC) + timedelta(hours=24),
            )
        await self.outbox.send(slug, email, "verify_email", token)

    async def verify_email(self, token: str, password: str) -> None:
        """Needs the password as well. Otherwise someone could sign up with a victim's address and
        gain access as soon as the victim clicks the link."""
        tenant_id = tenant_of_token(token)
        if tenant_id is None:
            raise _bad_token()
        async with self.database.tenant_tx(tenant_id) as db:
            row = await db.one(
                """SELECT v.id, v.user_id, u.password_hash FROM email_verifications v
                   JOIN users u ON u.id = v.user_id
                   WHERE v.token_hash = :h AND v.used_at IS NULL AND v.expires_at > now()
                   FOR UPDATE OF v""",
                h=sha256(token),
            )
            if row is None or not await verify_password(row["password_hash"], password):
                raise _bad_token()
            await db.run(
                "UPDATE email_verifications SET used_at = now() WHERE id = :i", i=row["id"]
            )
            await db.run("UPDATE users SET is_active = true WHERE id = :u", u=row["user_id"])
            await audit.record(
                db, "customer.verified", "user", row["user_id"], actor_id=row["user_id"]
            )

    # ------------------------------------------------------------ staff
    async def invite(self, db: Db, by: Principal, email: str, role: str, workspace: UUID) -> Row:
        email = email.lower()
        if await db.one("SELECT 1 FROM users WHERE email = CAST(:e AS citext)", e=email):
            raise conflict("user_exists", "A user with this email already exists")
        if not await db.one("SELECT 1 FROM workspaces WHERE id = :w", w=workspace):
            raise not_found("Workspace")
        await db.run(
            "DELETE FROM invitations WHERE email = CAST(:e AS citext) AND accepted_at IS NULL",
            e=email,
        )
        token = new_tenant_token(db.tenant_id)
        row = await db.insert(
            "invitations",
            email=email,
            role=role,
            workspace_id=workspace,
            token_hash=sha256(token),
            invited_by=by.user_id,
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
        await audit.record(
            db, "user.invited", "invitation", row["id"], actor_id=by.user_id, role=role
        )
        slug = await db.val("SELECT slug FROM tenants WHERE id = :t", t=db.tenant_id)
        await self.outbox.send(slug, email, "invitation", token)
        return row

    async def accept_invite(self, token: str, name: str, password: str) -> None:
        tenant_id = tenant_of_token(token)
        if tenant_id is None:
            raise _bad_token()
        password_hash = await hash_password(password)
        async with self.database.tenant_tx(tenant_id) as db:
            invite = await db.one(
                """SELECT * FROM invitations WHERE token_hash = :h AND accepted_at IS NULL
                   AND expires_at > now() FOR UPDATE""",
                h=sha256(token),
            )
            if invite is None:
                raise _bad_token()
            if await db.one("SELECT 1 FROM users WHERE email = :e", e=invite["email"]):
                raise _bad_token()
            user = await db.insert(
                "users",
                email=invite["email"],
                display_name=name,
                password_hash=password_hash,
                role=invite["role"],
            )
            await db.insert(
                "workspace_members", workspace_id=invite["workspace_id"], user_id=user["id"]
            )
            await db.run("UPDATE invitations SET accepted_at = now() WHERE id = :i", i=invite["id"])
            await audit.record(db, "user.joined", "user", user["id"], actor_id=user["id"])

    async def update_user(
        self, db: Db, by: Principal, user_id: UUID, role: str | None, active: bool | None
    ) -> Row:
        # Lock every administrator first, so two concurrent changes cannot remove the last one.
        admins = await db.all("SELECT id FROM users WHERE role='admin' AND is_active FOR UPDATE")
        user = await db.one("SELECT * FROM users WHERE id = :u FOR UPDATE", u=user_id)
        if user is None:
            raise not_found("User")
        if role and (user["role"] == "customer") != (role == "customer"):
            raise invalid("role_kind", "Customer and staff accounts cannot be converted")
        new_role, new_active = role or user["role"], user["is_active"] if active is None else active
        losing_admin = [a["id"] for a in admins] == [user_id]
        if losing_admin and (new_role != "admin" or not new_active):
            raise conflict("last_admin", "The organization needs at least one administrator")
        updated = await db.one(
            "UPDATE users SET role = :r, is_active = :a WHERE id = :u RETURNING *",
            r=new_role,
            a=new_active,
            u=user_id,
        )
        assert updated is not None  # noqa: S101
        if not new_active:
            await self.revoke_user(db, user_id)
        await audit.record(
            db,
            "user.updated",
            "user",
            user_id,
            actor_id=by.user_id,
            before={"role": user["role"], "is_active": user["is_active"]},
            after={"role": new_role, "is_active": new_active},
        )
        return updated


def check_password_strength(password: str) -> str:
    if len(password) < 12:
        raise ValueError("Use at least 12 characters")
    if re.fullmatch(r"(.)\1*", password):
        raise ValueError("Choose a less predictable password")
    return password
