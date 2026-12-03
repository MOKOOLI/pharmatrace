"""Trusted CLI for provisioning a regulator scoped to an existing tenant."""
from __future__ import annotations

import argparse
import getpass
import os

from pharmatrace.core.identity import IdentityStore
from pharmatrace.core.security import TokenSigner
from pharmatrace.core.service import TraceService


def main() -> None:
    parser = argparse.ArgumentParser(description="Provision a tenant-scoped regulator account")
    parser.add_argument("--org-id", required=True)
    parser.add_argument("--username", required=True)
    parser.add_argument("--db", default=os.getenv("PHARMATRACE_DB", "pharmatrace.db"))
    args = parser.parse_args()

    secret = os.getenv("PHARMATRACE_SECRET", "")
    if len(secret) < 32 or secret == "change-me-to-64-random-hex-chars":
        raise SystemExit("Set a strong PHARMATRACE_SECRET (at least 32 characters) before provisioning.")

    password = getpass.getpass("Regulator password (10+ characters): ")
    confirmation = getpass.getpass("Confirm password: ")
    if password != confirmation:
        raise SystemExit("Passwords do not match.")

    service = TraceService(args.db)
    identity = IdentityStore(service.conn, TokenSigner(secret))
    user_id = identity.provision_regulator_member(args.org_id, args.username, password)
    print(f"Regulator account provisioned for {args.org_id}. User ID: {user_id}")


if __name__ == "__main__":
    main()
