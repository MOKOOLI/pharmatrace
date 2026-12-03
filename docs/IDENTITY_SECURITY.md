# Organization Identity and Tenant Onboarding

## Security boundary

Public registration no longer accepts a caller-selected organization ID or role.
A user can join only by redeeming a short-lived, single-use invitation created by
an active administrator of that organization.

The identity repository is backed by the same SQLite connection used by the
traceability service. Password hashes use the existing PBKDF2-HMAC-SHA256 helper.
Invitation tokens are generated with a cryptographically secure random source;
only their SHA-256 digests are stored.

## Provisioning a first organization

The first organization administrator is provisioned out of band on the trusted
application host:

```bash
python scripts/provision_org.py \
  --org-id DIST-001 \
  --name "Example Pharmaceutical Distributor" \
  --kind distributor \
  --username owner@example.test
```

The script prompts for the initial password without echoing it. It refuses to run
without a configured strong `PHARMATRACE_SECRET`. Do not expose this bootstrap
operation as a public endpoint.

Supported organization kinds map to one operating role:
- manufacturer -> manufacturer
- distributor, logistics, importer -> distributor
- pharmacy, hospital -> pharmacy

Regulator identities remain an out-of-band administrative process and are scoped
to an existing organization:

```bash
python scripts/provision_regulator.py --org-id DIST-001 --username reviewer@example.test
```

A regulator cannot be invited through the organization self-service invitation
endpoint.

## Invitation and registration flow

1. An authenticated organization administrator calls `POST /org/invitations`
   with the role to grant and an expiry between 5 minutes and 7 days.
2. The invitation token is returned once. Deliver it to the intended colleague
   through a trusted channel; do not log it or place it in analytics.
3. The colleague calls `POST /auth/signup` with the invitation token, username,
   and password. The token can be consumed only once.
4. The user signs in with `POST /auth/login`, supplying username, password,
   and the organization ID they are joining.
5. Every authenticated API request validates the token against the current
   user, membership, and organization status. Deactivated memberships therefore
   invalidate previously issued tokens on the next request.

An existing username can join another organization only by proving the existing
account password during invitation redemption.

## Operational controls

- Organization administrators are represented by an explicit membership flag;
  ordinary members cannot invite others.
- A member cannot grant the regulator role.
- A role must match the organization's operating type.
- Membership deactivation is a soft disable; identity and audit-relevant records
  are retained.
- Tokens are scoped to one organization and one role.
- Cross-organization data access remains denied by the Business Core tenant guard.

## API request shapes

`POST /org/invitations`:

```json
{"role": "distributor", "ttl_seconds": 86400}
```

`POST /auth/signup`:

```json
{
  "invitation_token": "<single-use-token>",
  "username": "warehouse.operator",
  "password": "<strong-password>"
}
```

`POST /auth/login`:

```json
{
  "username": "warehouse.operator",
  "password": "<strong-password>",
  "org_id": "DIST-001"
}
```

## Production migration gates

This is a security foundation, not a production deployment approval. Before
handling real customer data, complete and test:
- PostgreSQL migration and Alembic versioning; SQLite is development-only.
- TLS termination, secret rotation, backup/restore drills, and key management.
- Rate limits and abuse monitoring for login, invitation redemption, and public
  verification endpoints.
- Email delivery with expiring, single-use invitation links if email onboarding
  is required.
- Administrative audit events for organization provisioning, invitation issue,
  invitation redemption, and membership deactivation.
- A data migration plan for any existing in-memory demo users; do not silently
  migrate untrusted caller-selected roles or organization IDs.
- Independent security review and tenant-isolation penetration tests.
