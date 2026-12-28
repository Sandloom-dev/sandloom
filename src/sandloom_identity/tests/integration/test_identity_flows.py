"""Integration tests for Identity module."""

import pyotp
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sandloom_identity.models.user import User
from sandloom_identity.tests.conftest import DEFAULT_PASSWORD
from sandloom_identity.utils import email_token_utils


@pytest.mark.integration
class TestIdentityIntegration:
    """Integration test cases for Identity module."""

    @pytest.mark.asyncio
    async def test_complete_user_registration_flow(
        self, async_client: AsyncClient, test_db: AsyncSession
    ) -> None:
        """Test complete user registration, verification, login, and /auth/me flow."""
        user_data = {
            "email": "integration@example.com",
            "full_name": "Integration User",
            "password": "TestPassword123!",
        }
        register_response = await async_client.post("/auth/register", json=user_data)
        assert register_response.status_code == 202, register_response.text
        assert set(register_response.json()) == {"message"}

        user_id = (
            await test_db.execute(
                select(User.id).where(User.email == user_data["email"])
            )
        ).scalar_one()
        verify_token = email_token_utils.generate_email_verification_token(user_id)
        verify_response = await async_client.post(
            "/auth/verify-email", json={"token": verify_token}
        )
        assert verify_response.status_code == 204, verify_response.text

        login_response = await async_client.post(
            "/auth/login",
            json={"email": user_data["email"], "password": user_data["password"]},
        )
        assert login_response.status_code == 200, login_response.text
        tokens = login_response.json()
        assert "access_token" in tokens

        headers = {"Authorization": f"Bearer {tokens['access_token']}"}
        me_response = await async_client.get("/auth/me", headers=headers)
        assert me_response.status_code == 200, me_response.text
        assert me_response.json()["email"] == user_data["email"]

    @pytest.mark.asyncio
    async def test_admin_role_management_flow(
        self, async_client: AsyncClient, admin_headers: dict[str, str]
    ) -> None:
        """Test complete admin role and permission management flow."""
        role_data = {
            "name": "Test Manager",
            "code": "test_manager",
            "description": "Test manager role",
        }
        create_role_response = await async_client.post(
            "/api/v1/roles", json=role_data, headers=admin_headers
        )
        assert create_role_response.status_code == 201, create_role_response.text
        role_id = create_role_response.json()["id"]

        perm_data = {
            "name": "Test Permission",
            "code": "test_permission",
            "description": "Test permission",
        }
        create_perm_response = await async_client.post(
            "/api/v1/permissions", json=perm_data, headers=admin_headers
        )
        assert create_perm_response.status_code == 201, create_perm_response.text
        perm_id = create_perm_response.json()["id"]

        assign_response = await async_client.post(
            f"/api/v1/roles/{role_id}/permissions/{perm_id}",
            headers=admin_headers,
        )
        assert assign_response.status_code == 204, assign_response.text

        get_role_response = await async_client.get(
            f"/api/v1/roles/{role_id}", headers=admin_headers
        )
        assert get_role_response.status_code == 200, get_role_response.text
        perm_ids = [p["id"] for p in get_role_response.json()["permissions"]]
        assert perm_id in perm_ids

    @pytest.mark.asyncio
    async def test_2fa_complete_flow(
        self, async_client: AsyncClient, authenticated_headers: dict[str, str]
    ) -> None:
        """Test complete 2FA init, enable, status, and backup-code disable flow."""
        status_response = await async_client.get(
            "/auth/2fa/status", headers=authenticated_headers
        )
        assert status_response.status_code == 200, status_response.text
        assert status_response.json()["enabled"] is False

        init_response = await async_client.post(
            "/auth/2fa/init",
            json={"current_password": DEFAULT_PASSWORD},
            headers=authenticated_headers,
        )
        assert init_response.status_code == 200, init_response.text
        init_data = init_response.json()
        assert init_data["secret"]
        assert init_data["qr_code"]
        assert init_data["backup_codes"]

        enable_response = await async_client.post(
            "/auth/2fa/enable",
            json={
                "otp": pyotp.TOTP(init_data["secret"]).now(),
                "current_password": DEFAULT_PASSWORD,
            },
            headers=authenticated_headers,
        )
        assert enable_response.status_code == 200, enable_response.text
        assert enable_response.json() == {"enabled": True, "has_backup_codes": True}

        enabled_status = await async_client.get(
            "/auth/2fa/status", headers=authenticated_headers
        )
        assert enabled_status.status_code == 200, enabled_status.text
        assert enabled_status.json() == {"enabled": True, "has_backup_codes": True}

        # Use a backup code so disabling in the same 30s TOTP step does not hit replay protection.
        disable_response = await async_client.post(
            "/auth/2fa/disable",
            json={
                "otp": init_data["backup_codes"][0],
                "current_password": DEFAULT_PASSWORD,
            },
            headers=authenticated_headers,
        )
        assert disable_response.status_code == 200, disable_response.text
        assert disable_response.json() == {"enabled": False, "has_backup_codes": False}

    @pytest.mark.asyncio
    async def test_user_role_assignment_flow(
        self,
        async_client: AsyncClient,
        admin_headers: dict[str, str],
        test_user: User,
    ) -> None:
        """Test complete user role assignment and revocation flow."""
        role_data = {
            "name": "Test User Role",
            "code": "test_user_role",
            "description": "Test role for user assignment",
        }
        create_role_response = await async_client.post(
            "/api/v1/roles", json=role_data, headers=admin_headers
        )
        assert create_role_response.status_code == 201, create_role_response.text
        role_id = create_role_response.json()["id"]

        assign_response = await async_client.post(
            f"/api/v1/users/{test_user.id}/roles/{role_id}",
            headers=admin_headers,
        )
        assert assign_response.status_code == 204, assign_response.text

        get_roles_response = await async_client.get(
            f"/api/v1/users/{test_user.id}/roles", headers=admin_headers
        )
        assert get_roles_response.status_code == 200, get_roles_response.text
        assert role_id in [r["id"] for r in get_roles_response.json()]

        revoke_response = await async_client.delete(
            f"/api/v1/users/{test_user.id}/roles/{role_id}",
            headers=admin_headers,
        )
        assert revoke_response.status_code == 204, revoke_response.text

        get_roles_after = await async_client.get(
            f"/api/v1/users/{test_user.id}/roles", headers=admin_headers
        )
        assert get_roles_after.status_code == 200, get_roles_after.text
        assert role_id not in [r["id"] for r in get_roles_after.json()]
