import unittest

from pharmatrace.core.identity import IdentityStore
from pharmatrace.core.security import AuthError, Role, TokenSigner
from pharmatrace.core.service import TraceService


class TestIdentityStore(unittest.TestCase):
    def setUp(self):
        self.trace = TraceService()
        self.signer = TokenSigner("identity-test-secret")
        self.identity = IdentityStore(self.trace.conn, self.signer)
        self.owner_id = self.identity.provision_organization(
            "DIST-A", "Distributor A", "distributor", "owner-a", "StrongPass!123"
        )
        self.owner_token = self.identity.authenticate(
            "OWNER-A", "StrongPass!123", "DIST-A"
        )
        self.owner = self.signer.verify(self.owner_token)

    def test_invitation_creates_persistent_member_and_token(self):
        invite = self.identity.create_invitation(self.owner, Role.DISTRIBUTOR)
        user_id = self.identity.accept_invitation(
            invite, "warehouse.user", "AnotherPass!123"
        )
        token = self.identity.authenticate(
            "warehouse.user", "AnotherPass!123", "DIST-A"
        )
        claims = self.signer.verify(token)
        self.assertEqual(claims["sub"], user_id)
        self.assertEqual(claims["org"], "DIST-A")
        self.identity.validate_claims(claims)

    def test_invitation_is_single_use(self):
        invite = self.identity.create_invitation(self.owner, Role.DISTRIBUTOR)
        self.identity.accept_invitation(invite, "new.member", "AnotherPass!123")
        with self.assertRaises(AuthError):
            self.identity.accept_invitation(invite, "second.member", "AnotherPass!123")

    def test_existing_account_requires_its_password_to_join_another_org(self):
        self.identity.provision_organization(
            "DIST-B", "Distributor B", "distributor", "owner-b", "OwnerBPass!123"
        )
        owner_b = self.signer.verify(
            self.identity.authenticate("owner-b", "OwnerBPass!123", "DIST-B")
        )
        invite = self.identity.create_invitation(owner_b, Role.DISTRIBUTOR)
        with self.assertRaises(AuthError):
            self.identity.accept_invitation(
                invite, "owner-a", "WrongPassword!123"
            )
        self.identity.accept_invitation(
            invite, "owner-a", "StrongPass!123"
        )

    def test_non_admin_member_cannot_invite(self):
        invite = self.identity.create_invitation(self.owner, Role.DISTRIBUTOR)
        self.identity.accept_invitation(invite, "staff.user", "StaffPass!123")
        staff = self.signer.verify(
            self.identity.authenticate("staff.user", "StaffPass!123", "DIST-A")
        )
        with self.assertRaises(AuthError):
            self.identity.create_invitation(staff, Role.DISTRIBUTOR)

    def test_deactivated_membership_invalidates_existing_token(self):
        invite = self.identity.create_invitation(self.owner, Role.DISTRIBUTOR)
        member_id = self.identity.accept_invitation(
            invite, "staff.user", "StaffPass!123"
        )
        member_claims = self.signer.verify(
            self.identity.authenticate("staff.user", "StaffPass!123", "DIST-A")
        )
        self.identity.deactivate_membership(self.owner, member_id)
        with self.assertRaises(AuthError):
            self.identity.validate_claims(member_claims)

    def test_regulator_role_cannot_be_invited(self):
        with self.assertRaises(AuthError):
            self.identity.create_invitation(self.owner, Role.REGULATOR)

    def test_regulator_can_only_be_provisioned_out_of_band(self):
        regulator_id = self.identity.provision_regulator_member(
            "DIST-A", "quality.regulator", "RegulatorPass!123"
        )
        token = self.identity.authenticate(
            "quality.regulator", "RegulatorPass!123", "DIST-A"
        )
        claims = self.signer.verify(token)
        self.assertEqual(claims["sub"], regulator_id)
        self.assertEqual(claims["role"], Role.REGULATOR.value)
        self.identity.validate_claims(claims)


if __name__ == "__main__":
    unittest.main()
