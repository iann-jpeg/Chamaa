from django.contrib import messages
from django.contrib.auth import login
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
import logging
import os
from django.db import IntegrityError
from django.db.models import F, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from django.utils import timezone
from .forms import MemberAuthenticationForm, MemberRegistrationForm, ensure_open_cycle_records
from .models import Member, MemberNotification, SupportTicket
from finance.models import Contribution, Cycle, CycleParticipant

logger = logging.getLogger(__name__)


def ensure_production_accounts():
    from django.contrib.auth import get_user_model
    from .models import Organization

    organization = Organization.objects.filter(
        slug="smcf"
    ).first()
    if organization is None:
        organization = Organization.objects.filter(
            slug="smart-moves-community-finance"
        ).first()
    if organization is None:
        organization = Organization.objects.filter(
            name="SMART MOVES COMMUNITY FINANCE"
        ).order_by("pk").first()
    if organization is None:
        try:
            organization = Organization.objects.create(
                name="SMART MOVES COMMUNITY FINANCE",
                slug="smart-moves-community-finance",
                status=Organization.Status.ACTIVE,
                is_active=True,
                allow_public_registration=True,
                require_admin_approval=True,
                country="Kenya",
            )
        except IntegrityError:
            organization = Organization.objects.filter(
                slug="smcf"
            ).first()
    if not organization.is_active or organization.status != Organization.Status.ACTIVE:
        organization.is_active = True
        organization.status = Organization.Status.ACTIVE
        organization.save(update_fields=["is_active", "status"])

    from .models import OrganizationMembership
    from finance.models import Cycle
    for duplicate in Organization.objects.filter(
        name="SMART MOVES COMMUNITY FINANCE"
    ).exclude(pk=organization.pk):
        if (
            not duplicate.member_set.exists()
            and not OrganizationMembership.objects.filter(organization=duplicate).exists()
            and not Cycle.objects.filter(organization=duplicate).exists()
        ):
            duplicate.delete()

    username = os.environ.get("DJANGO_SUPERUSER_USERNAME", "").strip()
    password = os.environ.get("DJANGO_SUPERUSER_PASSWORD", "")
    email = os.environ.get("DJANGO_SUPERUSER_EMAIL", "").strip()
    if username and password:
        User = get_user_model()
        user = User.objects.filter(username=username).first()
        if user is None:
            user = User(username=username, email=email)
        else:
            user.email = email or user.email
        user.is_superuser = True
        user.is_staff = True
        user.is_active = True
        user.set_password(password)
        user.save()


class MemberLoginView(LoginView):
    authentication_form = MemberAuthenticationForm
    template_name = "core/login.html"

    def get_success_url(self):
        redirect_url = self.get_redirect_url()
        if redirect_url:
            return redirect_url
        user = self.request.user
        if user.is_superuser:
            return "/administration/platform/"
        try:
            membership = getattr(user, "organizationmembership_set", None)
            if membership is not None:
                organization_admin = membership.filter(
                    is_active=True,
                    role="admin",
                ).first()
                if organization_admin:
                    return f"/administration/organization/{organization_admin.organization_id}/"
        except Exception:
            logger.exception("Could not resolve the organization redirect for authenticated user")
        return super().get_success_url()

    def form_valid(self, form):
        response = super().form_valid(form)
        if self.request.POST.get("remember") != "on":
            self.request.session.set_expiry(0)
        else:
            self.request.session.set_expiry(60 * 60 * 24 * 14)
        return response


def register(request):
    form = MemberRegistrationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            member = form.save()
        except Exception as exc:
            logger.exception("Member registration failed")
            if getattr(settings, "DEBUG", False):
                messages.error(request, f"Registration failed: {exc.__class__.__name__}: {exc}")
            else:
                messages.error(request, f"Registration could not be completed ({exc.__class__.__name__}: {exc}). Please try again.")
            return render(request, "core/register.html", {"form": form}, status=400)
        login(request, member.user, backend=settings.AUTHENTICATION_BACKENDS[0])
        messages.success(
            request,
            "Your membership is approved and active. Join any available cycle and pay its contribution through M-Pesa.",
        )
        return redirect("member-dashboard")
    return render(request, "core/register.html", {"form": form})


@login_required
def dashboard(request):
    member = get_object_or_404(Member, user=request.user)
    ensure_open_cycle_records(member)
    participations = CycleParticipant.objects.filter(member=member).select_related("cycle")
    all_contributions = Contribution.objects.filter(member=member).select_related("product")
    contributions = all_contributions.order_by("-due_date")[:6]
    mpesa_transactions = member.mpesa_transactions.order_by("-created_at")[:5]
    available_cycles = Cycle.objects.filter(
        organization=member.organization,
        status=Cycle.Status.RECRUITING,
    ).exclude(participants__member=member).order_by("starts_on", "name")
    contribution_totals = all_contributions.aggregate(
        due=Sum("amount_due"), paid=Sum("amount_paid")
    )
    total_due = contribution_totals["due"] or 0
    total_paid = contribution_totals["paid"] or 0
    active_participations = participations.filter(cycle__status=Cycle.Status.ACTIVE)
    next_contribution = all_contributions.filter(
        amount_paid__lt=F("amount_due"),
        due_date__gte=timezone.localdate(),
    ).order_by("due_date").first()
    next_payout = active_participations.filter(
        has_received_payout=False,
    ).order_by("number").first()
    payout_total = sum(
        (
            participation.cycle.payout_amount
            for participation in participations
            if participation.has_received_payout
        ),
        0,
    )
    return render(request, "core/dashboard.html", {
        "member": member,
        "notifications": member.notifications.all()[:5],
        "tickets": member.support_tickets.all()[:5],
        "participations": participations,
        "contributions": contributions,
        "total_paid": total_paid,
        "total_due": total_due,
        "outstanding_total": max(total_due - total_paid, 0),
        "contribution_progress": round((total_paid / total_due) * 100) if total_due else 0,
        "next_contribution": next_contribution,
        "next_payout": next_payout,
        "payout_total": payout_total,
        "mpesa_transactions": mpesa_transactions,
        "available_cycles": available_cycles,
    })


@login_required
@require_POST
def join_cycle(request, cycle_id):
    member = get_object_or_404(Member, user=request.user)
    cycle = get_object_or_404(
        Cycle,
        pk=cycle_id,
        organization=member.organization,
        status=Cycle.Status.RECRUITING,
    )
    ensure_open_cycle_records(member, Cycle.objects.filter(pk=cycle.pk))
    messages.success(request, f"You joined {cycle.name}. Your first contribution is ready for M-Pesa payment.")
    return redirect("member-dashboard")


@login_required
@require_POST
def create_support_ticket(request):
    member = get_object_or_404(Member, user=request.user)
    subject = request.POST.get("subject", "").strip()
    description = request.POST.get("description", "").strip()
    if not subject or not description:
        messages.error(request, "Subject and description are required.")
    else:
        SupportTicket.objects.create(member=member, subject=subject, description=description)
        messages.success(request, "Support ticket submitted.")
    return redirect("member-dashboard")


@login_required
@require_POST
def mark_notification_read(request, notification_id):
    notification = get_object_or_404(
        MemberNotification, pk=notification_id, member__user=request.user
    )
    from django.utils import timezone
    notification.read_at = timezone.now()
    notification.save(update_fields=["read_at"])
    return redirect("member-dashboard")
