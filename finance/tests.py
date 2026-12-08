from decimal import Decimal
import json
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from core.models import Member, Organization, OrganizationMembership
from .models import Account, Contribution, ContributionProduct, WalletWithdrawal
from .services import approve_withdrawal, initiate_mpesa_stk, post_entry
from django.utils import timezone
from unittest.mock import MagicMock, patch
from .models import MpesaTransaction
from .services import process_mpesa_callback

User = get_user_model()


class HealthCheckTests(TestCase):
    @override_settings(MONGODB_URI="mongodb://example.invalid")
    @patch("finance.views.connection")
    def test_mongodb_health_check_only_pings_database(self, mock_connection):
        response = self.client.get("/api/health/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "service": "chamaa",
            "status": "ok",
            "database": "mongodb-atlas",
        })
        mock_connection.ensure_connection.assert_called_once_with()
        mock_connection.connection.admin.command.assert_called_once_with("ping")
        mock_connection.connection.get_database.assert_not_called()

    @override_settings(MONGODB_URI="mongodb://example.invalid")
    @patch("finance.views.connection")
    def test_mongodb_health_check_reports_unavailable_database(self, mock_connection):
        mock_connection.connection.admin.command.side_effect = RuntimeError("unavailable")

        response = self.client.get("/api/health/")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["status"], "degraded")


class LedgerTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(name="SMCF", slug="smcf")
        self.user = User.objects.create_user(username="member", password="safe-password")
        OrganizationMembership.objects.create(
            organization=self.organization, user=self.user, role="member"
        )
        self.member = Member.objects.create(
            organization=self.organization, user=self.user, membership_number="SMCF-0001"
        )
        self.account = Account.objects.create(
            organization=self.organization,
            member=self.member,
            name="SMCF-0001 Savings",
            kind=Account.Kind.SAVINGS,
        )

    def test_duplicate_reference_is_idempotent(self):
        post_entry(
            account=self.account,
            reference="PAY-1",
            description="Contribution",
            amount=Decimal("214.00"),
        )
        duplicate = post_entry(
            account=self.account,
            reference="PAY-1",
            description="Callback retry",
            amount=Decimal("214.00"),
        )
        self.assertEqual(self.account.entries.count(), 1)
        self.assertEqual(duplicate.amount, Decimal("214.00"))

    def test_account_endpoint_is_tenant_scoped(self):
        other_org = Organization.objects.create(name="Other", slug="other")
        other_account = Account.objects.create(
            organization=other_org, name="Other savings", kind=Account.Kind.SAVINGS
        )
        self.client.force_login(self.user)
        response = self.client.get(f"/api/accounts/{other_account.pk}/")
        self.assertEqual(response.status_code, 404)

    def test_withdrawal_requires_approval_role_and_balance(self):
        wallet = Account.objects.create(
            organization=self.organization,
            member=self.member,
            name="SMCF-0001 Wallet",
            kind=Account.Kind.WALLET,
        )
        post_entry(account=wallet, reference="DEP-1", description="Deposit", amount="100")
        withdrawal = WalletWithdrawal.objects.create(
            organization=self.organization,
            member=self.member,
            reference="WD-1",
            amount=Decimal("75"),
        )
        with self.assertRaises(PermissionError):
            approve_withdrawal(withdrawal, self.user)
        OrganizationMembership.objects.filter(
            organization=self.organization, user=self.user
        ).update(role=OrganizationMembership.Role.TREASURER)
        approve_withdrawal(withdrawal, self.user)
        self.assertEqual(withdrawal.status, WalletWithdrawal.Status.APPROVED)

    def test_mpesa_success_callback_records_receipt(self):
        transaction = MpesaTransaction.objects.create(
            member=self.member,
            phone="254700000001",
            amount=Decimal("500"),
            checkout_request_id="checkout-test-123",
        )
        process_mpesa_callback({
            "Body": {
                "stkCallback": {
                    "CheckoutRequestID": "checkout-test-123",
                    "ResultCode": 0,
                    "ResultDesc": "The service request is processed successfully.",
                    "CallbackMetadata": {
                        "Item": [
                            {"Name": "Amount", "Value": 500},
                            {"Name": "MpesaReceiptNumber", "Value": "TESTRECEIPT1"},
                        ]
                    },
                }
            }
        })
        transaction.refresh_from_db()
        self.assertEqual(transaction.status, MpesaTransaction.Status.SUCCESS)
        self.assertEqual(transaction.mpesa_receipt, "TESTRECEIPT1")

    @patch.dict("os.environ", {
        "MPESA_ENVIRONMENT": "sandbox",
        "MPESA_CONSUMER_KEY": "test-key",
        "MPESA_CONSUMER_SECRET": "test-secret",
        "MPESA_SHORTCODE": "174379",
        "MPESA_PASSKEY": "test-passkey",
        "MPESA_CALLBACK_URL": "https://example.test/api/mpesa/callback/",
    })
    @patch("finance.services.urllib_request.urlopen")
    def test_member_contribution_payment_requests_mpesa_stk_prompt(self, mock_urlopen):
        product = ContributionProduct.objects.create(
            organization=self.organization,
            name="Weekly savings",
            amount=Decimal("500"),
        )
        contribution = Contribution.objects.create(
            organization=self.organization,
            member=self.member,
            product=product,
            due_date=timezone.now().date(),
            amount_due=Decimal("500"),
        )
        oauth_response = MagicMock()
        oauth_response.__enter__.return_value.read.return_value = b'{"access_token":"test-token"}'
        stk_response = MagicMock()
        stk_response.__enter__.return_value.read.return_value = (
            b'{"ResponseCode":"0","MerchantRequestID":"merchant-1",'
            b'"CheckoutRequestID":"checkout-1"}'
        )
        mock_urlopen.side_effect = [oauth_response, stk_response]
        self.member.phone = "254711111111"
        self.member.save(update_fields=["phone"])
        self.client.force_login(self.user)

        response = self.client.post("/api/mpesa/pay/", {
            "contribution": str(contribution.pk),
            "phone": "0700000001",
            "amount": "500",
        })

        self.assertEqual(response.status_code, 202)
        transaction = MpesaTransaction.objects.get(contribution=contribution)
        self.assertEqual(response.json()["id"], str(transaction.id))
        self.assertEqual(transaction.phone, "254700000001")
        self.assertEqual(self.member.phone, "254711111111")
        stk_request = mock_urlopen.call_args_list[1].args[0]
        self.assertEqual(
            stk_request.full_url,
            "https://sandbox.safaricom.co.ke/mpesa/stkpush/v1/processrequest",
        )
        self.assertEqual(json.loads(stk_request.data)["Amount"], 500)
        self.assertEqual(json.loads(stk_request.data)["PhoneNumber"], "254700000001")

    def test_mpesa_callback_retry_is_idempotent(self):
        product = ContributionProduct.objects.create(
            organization=self.organization,
            name="Weekly savings",
            amount=Decimal("500"),
        )
        contribution = Contribution.objects.create(
            organization=self.organization,
            member=self.member,
            product=product,
            due_date=timezone.now().date(),
            amount_due=Decimal("500"),
        )
        transaction = MpesaTransaction.objects.create(
            member=self.member,
            contribution=contribution,
            phone="254700000001",
            amount=Decimal("500"),
            checkout_request_id="checkout-retry-123",
        )
        payload = {
            "Body": {
                "stkCallback": {
                    "CheckoutRequestID": "checkout-retry-123",
                    "ResultCode": 0,
                    "ResultDesc": "Success",
                    "CallbackMetadata": {"Item": [
                        {"Name": "Amount", "Value": 500},
                        {"Name": "MpesaReceiptNumber", "Value": "RETRY1"},
                    ]},
                }
            }
        }
        process_mpesa_callback(payload)
        process_mpesa_callback(payload)
        contribution.refresh_from_db()
        self.assertEqual(contribution.amount_paid, Decimal("500.00"))
