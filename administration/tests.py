from django.contrib.auth import get_user_model
from django.contrib import admin
from django.core.management import call_command
from django.test import TestCase
from django.urls import resolve, reverse
from bson import ObjectId
from core.models import Member, Organization, OrganizationMembership
from finance.models import Contribution, Cycle, CycleParticipant
from .models import AdministrativeAuditLog
from unittest.mock import patch

User = get_user_model()


class AdministrationSecurityTests(TestCase):
    def setUp(self):
        self.super_admin = User.objects.create_superuser("platform-owner", "owner@example.com", "Strong-password-123")
        self.organization_a = Organization.objects.create(name="Chama A", slug="chama-a", status=Organization.Status.ACTIVE)
        self.organization_b = Organization.objects.create(name="Chama B", slug="chama-b", status=Organization.Status.ACTIVE)
        self.admin_a = User.objects.create_user("admin-a", password="Strong-password-123")
        OrganizationMembership.objects.create(
            organization=self.organization_a, user=self.admin_a, role=OrganizationMembership.Role.ADMIN
        )

    def test_super_admin_platform_dashboard(self):
        self.client.force_login(self.super_admin)
        response = self.client.get("/administration/platform/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Platform overview")

    def test_super_admin_can_access_django_admin_with_email(self):
        login_page = self.client.get("/admin/login/?next=/admin/")
        self.assertTemplateUsed(login_page, "core/login.html")
        self.assertContains(login_page, 'id="react-login"')
        response = self.client.post("/admin/login/", {
            "username": self.super_admin.email,
            "password": "Strong-password-123",
            "next": "/admin/",
        })
        self.assertRedirects(response, "/admin/", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/admin/").status_code, 200)

    def test_registered_admin_list_and_add_pages_render(self):
        self.client.force_login(self.super_admin)

        for model in admin.site._registry:
            model_path = f"{model._meta.app_label}/{model._meta.model_name}"
            with self.subTest(model=model_path):
                list_response = self.client.get(f"/admin/{model_path}/")
                self.assertEqual(list_response.status_code, 200)

                add_response = self.client.get(f"/admin/{model_path}/add/")
                self.assertEqual(add_response.status_code, 200)

    def test_super_admin_can_create_user_from_django_admin(self):
        self.client.force_login(self.super_admin)
        response = self.client.post("/admin/accounts/user/add/", {
            "username": "admin-created-user",
            "usable_password": "true",
            "password1": "Strong-password-456",
            "password2": "Strong-password-456",
        })

        self.assertEqual(response.status_code, 302)
        created_user = User.objects.get(username="admin-created-user")
        self.assertEqual(
            response["Location"],
            f"/admin/accounts/user/{created_user.pk}/change/",
        )

    def test_platform_organization_route_accepts_mongodb_object_id(self):
        organization_id = ObjectId()
        url = reverse("platform-organization-detail", args=[organization_id])
        self.assertEqual(
            url,
            f"/administration/platform/organizations/{organization_id}/",
        )
        self.assertEqual(
            resolve(url).kwargs["organization_id"],
            str(organization_id),
        )

    def test_superadmin_bootstrap_can_create_account_from_email_only(self):
        with patch.dict("os.environ", {
            "DJANGO_SUPERUSER_USERNAME": "",
            "DJANGO_SUPERUSER_EMAIL": "bootstrap@example.com",
            "DJANGO_SUPERUSER_PASSWORD": "Strong-password-456",
        }):
            call_command("ensure_superadmin")

        admin = User.objects.get(email="bootstrap@example.com")
        self.assertTrue(admin.is_superuser)
        self.assertTrue(admin.is_staff)
        self.assertTrue(admin.is_active)
        self.assertTrue(admin.check_password("Strong-password-456"))
        self.assertEqual(admin.username, "bootstrap@example.com")

    def test_organization_admin_cannot_access_other_organization(self):
        self.client.force_login(self.admin_a)
        response = self.client.get(f"/administration/organization/{self.organization_b.pk}/")
        self.assertEqual(response.status_code, 404)

    def test_organization_admin_can_only_view_assigned_organization(self):
        self.client.force_login(self.admin_a)
        response = self.client.get(f"/administration/organization/{self.organization_a.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Chama A")

    def test_organization_admin_can_open_cycle_for_members_to_pay(self):
        member_user = User.objects.create_user("cycle-member", password="Strong-password-123")
        member = Member.objects.create(
            organization=self.organization_a,
            user=member_user,
            membership_number="CHAMA-A-MEMBER",
            phone="254700000001",
        )
        self.client.force_login(self.admin_a)
        dashboard_response = self.client.get(
            f"/administration/organization/{self.organization_a.pk}/"
        )
        self.assertContains(dashboard_response, "Create an open cycle")

        response = self.client.post(
            f"/administration/organization/{self.organization_a.pk}/",
            {
                "action": "create_cycle",
                "name": "Community savings",
                "reference": "SAVINGS-2026",
                "contribution_amount": "500",
                "frequency": "monthly",
                "target_participants": "10",
                "payout_amount": "5000",
                "starts_on": "",
                "ends_on": "",
            },
        )

        self.assertRedirects(response, f"/administration/organization/{self.organization_a.pk}/")
        cycle = Cycle.objects.get(organization=self.organization_a, reference="SAVINGS-2026")
        self.assertEqual(cycle.status, Cycle.Status.RECRUITING)
        self.assertTrue(
            AdministrativeAuditLog.objects.filter(
                organization=self.organization_a,
                action="cycle_created",
                target_id=str(cycle.pk),
            ).exists()
        )

        self.client.force_login(member_user)
        member_response = self.client.get("/account/dashboard/")

        self.assertEqual(member_response.status_code, 200)
        self.assertContains(member_response, "Community savings")
        self.assertContains(member_response, 'id="mpesa-payment-dialog"')
        self.assertContains(member_response, "Pay with M-Pesa")
        self.assertTrue(CycleParticipant.objects.filter(cycle=cycle, member=member).exists())
        self.assertTrue(Contribution.objects.filter(member=member, amount_due=500).exists())

    def test_member_cannot_create_organization_cycle(self):
        member_user = User.objects.create_user("regular-member", password="Strong-password-123")
        OrganizationMembership.objects.create(
            organization=self.organization_a,
            user=member_user,
            role=OrganizationMembership.Role.MEMBER,
        )
        self.client.force_login(member_user)

        response = self.client.post(
            f"/administration/organization/{self.organization_a.pk}/",
            {"action": "create_cycle", "name": "Unauthorized cycle"},
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Cycle.objects.filter(organization=self.organization_a).exists())

    def test_audit_logs_are_immutable(self):
        log = AdministrativeAuditLog.objects.create(actor=self.admin_a, action="member_approved")
        with self.assertRaises(PermissionError):
            log.save()
        with self.assertRaises(PermissionError):
            log.delete()

    def test_super_admin_using_organization_url_is_redirected_to_detail(self):
        self.client.force_login(self.super_admin)
        response = self.client.get(f"/administration/organization/{self.organization_a.pk}/")
        self.assertRedirects(
            response,
            f"/administration/platform/organizations/{self.organization_a.pk}/",
            fetch_redirect_response=False,
        )

    def test_super_admin_login_redirects_to_platform(self):
        response = self.client.post("/account/login/", {
            "username": "platform-owner",
            "password": "Strong-password-123",
        })
        self.assertRedirects(
            response,
            "/administration/platform/",
            fetch_redirect_response=False,
        )

    def test_administration_login_url_uses_the_shared_login_form(self):
        response = self.client.get("/administration/login/")
        self.assertRedirects(
            response,
            "/account/login/",
            fetch_redirect_response=False,
        )

    def test_superadmin_setup_creates_the_only_superadmin(self):
        User.objects.filter(pk=self.super_admin.pk).delete()
        response = self.client.post("/administration/setup/", {
            "username": "first-owner",
            "email": "first-owner@example.com",
            "password": "Strong-password-123",
            "confirm_password": "Strong-password-123",
        })
        self.assertRedirects(response, "/account/login/", fetch_redirect_response=False)
        self.assertTrue(User.objects.get(username="first-owner").is_superuser)
        self.assertRedirects(
            self.client.get("/administration/setup/"),
            "/account/login/",
            fetch_redirect_response=False,
        )

    def test_authenticated_super_admin_can_open_administration_login(self):
        self.client.force_login(self.super_admin)
        response = self.client.get("/administration/login/")
        self.assertRedirects(
            response,
            "/administration/my-workspace/",
            fetch_redirect_response=False,
        )

    def test_organization_admin_login_redirects_to_assigned_organization(self):
        response = self.client.post("/account/login/", {
            "username": "admin-a",
            "password": "Strong-password-123",
        })
        self.assertRedirects(
            response,
            f"/administration/organization/{self.organization_a.pk}/",
            fetch_redirect_response=False,
        )
