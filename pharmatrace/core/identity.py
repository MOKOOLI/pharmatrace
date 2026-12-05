"""Persistent, invitation-based organization identity for PharmaTrace.

Provisioning is a trusted operator action. Public users can only join an existing
organization through a short-lived, single-use invitation; they cannot choose a
role or organization during registration.
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager

from .security import AuthError, Role, TokenSigner, hash_password, require, verify_password

IDENTITY_SCHEMA = """
CREATE TABLE IF NOT EXISTS organizations (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN (
        'manufacturer','distributor','pharmacy','hospital','logistics','importer','other'
    )),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','suspended')),
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS identity_users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS organization_memberships (
    org_id TEXT NOT NULL REFERENCES organizations(id),
    user_id TEXT NOT NULL REFERENCES identity_users(id),
    role TEXT NOT NULL CHECK (role IN ('regulator','manufacturer','distributor','pharmacy')),
    is_admin INTEGER NOT NULL DEFAULT 0 CHECK (is_admin IN (0,1)),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
    created_at REAL NOT NULL,
    PRIMARY KEY(org_id, user_id)
);
CREATE TABLE IF NOT EXISTS organization_invitations (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES organizations(id),
    token_hash TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL CHECK (role IN ('manufacturer','distributor','pharmacy')),
    created_by TEXT NOT NULL REFERENCES identity_users(id),
    expires_at REAL NOT NULL,
    accepted_at REAL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_identity_memberships_user
    ON organization_memberships(user_id, active);
CREATE INDEX IF NOT EXISTS idx_identity_invitations_org
    ON organization_invitations(org_id, expires_at, accepted_at);
"""

_ORG_ROLE = {
    "manufacturer": Role.MANUFACTURER,
    "distributor": Role.DISTRIBUTOR,
    "pharmacy": Role.PHARMACY,
    "hospital": Role.PHARMACY,
    "logistics": Role.DISTRIBUTOR,
    "importer": Role.DISTRIBUTOR,
}


class IdentityStore:
    """SQLite-backed identity and organization membership repository."""

    def __init__(self, conn: sqlite3.Connection, signer: TokenSigner):
        self.conn = conn
        self.signer = signer
        self.conn.executescript(IDENTITY_SCHEMA)

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    @staticmethod
    def _username(value: str) -> str:
        if not isinstance(value, str):
            raise AuthError("invalid username")
        value = value.strip().casefold()
        if not 3 <= len(value) <= 80 or any(ch.isspace() for ch in value):
            raise AuthError("username must be 3-80 characters without spaces")
        return value

    @staticmethod
    def _role_for_org(kind: str) -> Role:
        role = _ORG_ROLE.get(kind)
        if role is None:
            raise AuthError("organization type is not enabled for self-service membership")
        return role

    def provision_organization(
        self, org_id: str, name: str, kind: str, owner_username: str, owner_password: str
    ) -> str:
        """Trusted bootstrap only: create an organization and its first admin."""
        expected_role = self._role_for_org(kind)
        username = self._username(owner_username)
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 160:
            raise ValueError("organization name is required (max 160 characters)")
        password_hash = hash_password(owner_password)
        user_id = secrets.token_hex(16)
        now = time.time()
        with self._transaction():
            self.conn.execute(
                "INSERT INTO organizations(id,name,kind,created_at) VALUES(?,?,?,?)",
                (org_id, name.strip(), kind, now),
            )
            self.conn.execute(
                "INSERT INTO identity_users(id,username,password_hash,created_at) VALUES(?,?,?,?)",
                (user_id, username, password_hash, now),
            )
            self.conn.execute(
                """INSERT INTO organization_memberships
                   (org_id,user_id,role,is_admin,created_at) VALUES(?,?,?,?,?)""",
                (org_id, user_id, expected_role.value, 1, now),
            )
        return user_id

    def provision_regulator_member(
        self, org_id: str, username: str, password: str
    ) -> str:
        """Trusted operator path for a regulator scoped to one organization."""
        username = self._username(username)
        password_hash = hash_password(password)
        now = time.time()
        user_id = secrets.token_hex(16)
        with self._transaction():
            org = self.conn.execute(
                "SELECT status FROM organizations WHERE id=?", (org_id,)
            ).fetchone()
            if not org or org[0] != "active":
                raise AuthError("active organization required for regulator scope")
            self.conn.execute(
                "INSERT INTO identity_users(id,username,password_hash,created_at) VALUES(?,?,?,?)",
                (user_id, username, password_hash, now),
            )
            self.conn.execute(
                """INSERT INTO organization_memberships
                   (org_id,user_id,role,is_admin,created_at) VALUES(?,?,?,0,?)""",
                (org_id, user_id, Role.REGULATOR.value, now),
            )
        return user_id

    def create_invitation(self, claims: dict, role: Role, ttl_seconds: int = 86400) -> str:
        """Create a single-use invitation; only an active organization admin may do so."""
        if ttl_seconds < 300 or ttl_seconds > 7 * 86400:
            raise ValueError("invitation lifetime must be between 5 minutes and 7 days")
        if role == Role.REGULATOR:
            raise AuthError("regulator accounts must be provisioned out of band")
        require(claims, "org:members:manage")
        membership = self.conn.execute(
            """SELECT m.is_admin,o.kind,o.status FROM organization_memberships m
               JOIN organizations o ON o.id=m.org_id
               JOIN identity_users u ON u.id=m.user_id
               WHERE m.org_id=? AND m.user_id=? AND m.active=1 AND u.active=1""",
            (claims.get("org"), claims.get("sub")),
        ).fetchone()
        if not membership or not membership[0] or membership[2] != "active":
            raise AuthError("active organization administrator required")
        expected_role = self._role_for_org(membership[1])
        if role != expected_role:
            raise AuthError("role does not match the organization's operating type")
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        now = time.time()
        self.conn.execute(
            """INSERT INTO organization_invitations
               (id,org_id,token_hash,role,created_by,expires_at,created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (secrets.token_hex(16), claims["org"], token_hash, role.value,
             claims["sub"], now + ttl_seconds, now),
        )
        return token

    def accept_invitation(self, token: str, username: str, password: str) -> str:
        """Create or attach a user account and consume an invitation atomically."""
        if not isinstance(token, str) or not token or len(token) > 256:
            raise AuthError("invalid or expired invitation")
        username = self._username(username)
        now = time.time()
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with self._transaction():
            invitation = self.conn.execute(
                """SELECT id,org_id,role,expires_at,accepted_at
                   FROM organization_invitations WHERE token_hash=?""",
                (token_hash,),
            ).fetchone()
            if not invitation or invitation[3] <= now or invitation[4] is not None:
                raise AuthError("invalid or expired invitation")
            invite_id, org_id, role, _, _ = invitation
            org = self.conn.execute(
                "SELECT status FROM organizations WHERE id=?", (org_id,)
            ).fetchone()
            if not org or org[0] != "active":
                raise AuthError("organization is not active")
            user = self.conn.execute(
                "SELECT id,active FROM identity_users WHERE username=?", (username,)
            ).fetchone()
            if user:
                user_id, active = user
                if not active or not verify_password(password, self.conn.execute(
                    "SELECT password_hash FROM identity_users WHERE id=?", (user_id,)
                ).fetchone()[0]):
                    raise AuthError("invalid credentials")
            else:
                user_id = secrets.token_hex(16)
                self.conn.execute(
                    """INSERT INTO identity_users(id,username,password_hash,created_at)
                       VALUES(?,?,?,?)""",
                    (user_id, username, hash_password(password), now),
                )
            self.conn.execute(
                """INSERT INTO organization_memberships
                   (org_id,user_id,role,is_admin,created_at) VALUES(?,?,?,0,?)""",
                (org_id, user_id, role, now),
            )
            self.conn.execute(
                "UPDATE organization_invitations SET accepted_at=? WHERE id=? AND accepted_at IS NULL",
                (now, invite_id),
            )
        return user_id

    def authenticate(self, username: str, password: str, org_id: str) -> str:
        """Authenticate credentials and issue a token only for an active membership."""
        username = self._username(username)
        row = self.conn.execute(
            """SELECT u.id,u.password_hash,u.active,m.role,o.status
               FROM identity_users u
               JOIN organization_memberships m ON m.user_id=u.id
               JOIN organizations o ON o.id=m.org_id
               WHERE u.username=? AND m.org_id=? AND m.active=1""",
            (username, org_id),
        ).fetchone()
        if not row or not row[2] or row[4] != "active" or not verify_password(password, row[1]):
            raise AuthError("invalid credentials")
        return self.signer.issue(row[0], Role(row[3]), org_id)

    def validate_claims(self, claims: dict) -> dict:
        """Reject tokens whose user, membership, or organization was disabled."""
        row = self.conn.execute(
            """SELECT u.active,m.active,o.status,m.role
               FROM identity_users u
               JOIN organization_memberships m ON m.user_id=u.id
               JOIN organizations o ON o.id=m.org_id
               WHERE u.id=? AND m.org_id=?""",
            (claims.get("sub"), claims.get("org")),
        ).fetchone()
        if not row or not row[0] or not row[1] or row[2] != "active":
            raise AuthError("account or organization membership is inactive")
        if row[3] != claims.get("role"):
            raise AuthError("token role no longer matches organization membership")
        return claims

    def deactivate_membership(self, claims: dict, user_id: str) -> None:
        """Disable a member without deleting the audit-relevant identity record."""
        require(claims, "org:members:manage")
        actor = self.conn.execute(
            """SELECT is_admin FROM organization_memberships
               WHERE org_id=? AND user_id=? AND active=1""",
            (claims.get("org"), claims.get("sub")),
        ).fetchone()
        if not actor or not actor[0]:
            raise AuthError("active organization administrator required")
        if user_id == claims.get("sub"):
            raise AuthError("administrators cannot deactivate their own membership")
        cur = self.conn.execute(
            """UPDATE organization_memberships SET active=0
               WHERE org_id=? AND user_id=? AND active=1""",
            (claims.get("org"), user_id),
        )
        if cur.rowcount != 1:
            raise AuthError("active organization membership not found")
