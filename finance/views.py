import json
import logging
from decimal import Decimal
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.contrib.auth.decorators import login_required
from core.models import OrganizationMembership
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.csrf import csrf_exempt
from django.conf import settings
from django.db import connection
from .models import Account, WalletWithdrawal
from .services import (
    approve_withdrawal,
    get_or_create_member_account,
    initiate_mpesa_stk,
    post_entry,
    process_mpesa_callback,
)

logger = logging.getLogger(__name__)


@require_GET
def health(request):
    database_status = "mongodb-atlas" if getattr(settings, "MONGODB_URI", "") else "sqlite"
    if database_status == "mongodb-atlas":
        try:
            connection.ensure_connection()
            connection.connection.admin.command("ping")
        except Exception:
            logger.exception("Database health check failed")
            return JsonResponse({
                "service": "chamaa",
                "status": "degraded",
                "database": database_status,
                "error": "Database connection unavailable",
            }, status=503)
    return JsonResponse({
        "service": "chamaa",
        "status": "ok",
        "database": database_status,
    })


def visible_account(request, account_id):
    return get_object_or_404(
        Account.objects.filter(
            organization__organizationmembership__user=request.user,
            organization__organizationmembership__is_active=True,
        ),
        pk=account_id,
    )


@login_required
@require_GET
def account_detail(request, account_id):
    account = visible_account(request, account_id)
    return JsonResponse({
        "id": account.id,
        "name": account.name,
        "kind": account.kind,
        "currency": account.currency,
        "balance": str(account.balance),
    })


@login_required
@require_POST
def create_entry(request, account_id):
    try:
        account = visible_account(request, account_id)
        if not OrganizationMembership.objects.filter(
            organization=account.organization,
            user=request.user,
            role__in=[
                OrganizationMembership.Role.ADMIN,
                OrganizationMembership.Role.TREASURER,
            ],
            is_active=True,
        ).exists():
            return JsonResponse({"error": "Insufficient permission to post ledger entries."}, status=403)
        payload = json.loads(request.body)
        entry = post_entry(
            account=account,
            reference=payload["reference"],
            description=payload["description"],
            amount=payload["amount"],
        )
    except (KeyError, ValueError, Account.DoesNotExist, json.JSONDecodeError) as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse(
        {"id": entry.id, "reference": entry.reference, "amount": str(entry.amount)},
        status=201,
    )


@login_required
@require_POST
def request_withdrawal(request):
    if not hasattr(request.user, "member_profile"):
        return JsonResponse({"error": "Only members can request withdrawals."}, status=403)
    try:
        payload = json.loads(request.body)
        amount = payload["amount"]
        withdrawal = WalletWithdrawal.objects.create(
            organization=request.user.member_profile.organization,
            member=request.user.member_profile,
            reference=payload["reference"],
            amount=amount,
            fee=payload.get("fee", 0),
        )
        wallet = get_or_create_member_account(request.user.member_profile, Account.Kind.WALLET)
        if wallet.balance < withdrawal.amount + withdrawal.fee:
            withdrawal.delete()
            return JsonResponse({"error": "Insufficient wallet balance."}, status=400)
    except (KeyError, ValueError, Account.DoesNotExist, json.JSONDecodeError) as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"id": withdrawal.id, "status": withdrawal.status}, status=201)


@login_required
@require_POST
def approve_withdrawal_view(request, withdrawal_id):
    withdrawal = get_object_or_404(
        WalletWithdrawal,
        pk=withdrawal_id,
        organization__organizationmembership__user=request.user,
        organization__organizationmembership__is_active=True,
    )
    try:
        approve_withdrawal(withdrawal, request.user)
    except (ValueError, PermissionError) as exc:
        return JsonResponse({"error": str(exc)}, status=403)
    return JsonResponse({"id": withdrawal.id, "status": withdrawal.status})


@login_required
@require_POST
def initiate_mpesa_payment(request):
    if not hasattr(request.user, "member_profile"):
        return JsonResponse({"error": "Only members can pay cycle contributions."}, status=403)

    contribution_id = request.POST.get("contribution")
    phone = request.POST.get("phone", "")
    amount = request.POST.get("amount", "")
    try:
        from .models import Contribution

        contribution = Contribution.objects.get(
            pk=contribution_id,
            member=request.user.member_profile,
        )
        transaction = initiate_mpesa_stk(
            member=request.user.member_profile,
            contribution=contribution,
            phone=phone,
            amount=amount,
        )
    except Contribution.DoesNotExist:
        return JsonResponse({"error": "Contribution not found."}, status=404)
    except (KeyError, ValueError, ArithmeticError) as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    except RuntimeError as exc:
        return JsonResponse({"error": str(exc)}, status=502)

    return JsonResponse(
        {
            "id": str(transaction.id),
            "checkout_request_id": transaction.checkout_request_id,
            "status": transaction.status,
        },
        status=202,
    )


@login_required
@require_GET
def mpesa_payment_status(request, transaction_id):
    transaction = get_object_or_404(
        request.user.member_profile.mpesa_transactions,
        pk=transaction_id,
    )
    return JsonResponse(
        {
            "id": str(transaction.id),
            "status": transaction.status,
            "result_description": transaction.result_description,
            "mpesa_receipt": transaction.mpesa_receipt,
        }
    )


@csrf_exempt
@require_POST
def mpesa_callback(request):
    try:
        payload = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({"ResultCode": 1, "ResultDesc": "Invalid JSON"}, status=400)
    process_mpesa_callback(payload)
    return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})
