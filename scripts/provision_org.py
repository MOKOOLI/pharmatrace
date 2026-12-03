"""Trusted CLI for bootstrapping a PharmaTrace organization owner.

Run locally on the application host. Never expose this operation as a public API.
"""
from __future__ import annotations

import argparse
import getpass
import os

from pharmatrace.core.identity import IdentityStore
from pharmatrace.core.security import TokenSigner
from pharmatrace.core.service import TraceService


def main() -> None:
    parser = argparse.ArgumentParser(description="Provision a PharmaTrace tenant and its first administrator")
    parser.add_argument("--org-id", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument(
        "--kind",
        required=True,
        choices=["manufacturer", "distributor", "pharmacy", "hospital", "logistics", "importer"],
    )
    parser.add_argument("--username", required=True)
    parser.add_argument("--db", default=os.getenv("PHARMATRACE_DB", "pharmatrace.db"))
    args = parser.parse_args()

    secret = os.getenv("PHARMATRACE_SECRET", "")
    if len(secret) < 32 or secret == "change-me-to-64-random-hex-chars":
        raise SystemExit("Set a strong PHARMATRACE_SECRET (at least 32 characters) before provisioning.")

    password = getpass.getpass("Initial owner password (10+ characters): ")
    confirmation = getpass.getpass("Confirm password: ")
    if password != confirmation:
        raise SystemExit("Passwords do not match.")

    service = TraceService(args.db)
    identity = IdentityStore(service.conn, TokenSigner(secret))
    user_id = identity.provision_organization(
        args.org_id, args.name, args.kind, args.username, password
    )
    print(f"Organization provisioned. Initial administrator user ID: {user_id}")


if __name__ == "__main__":
    main()
