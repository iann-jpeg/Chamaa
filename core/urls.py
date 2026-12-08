from django.contrib.auth.views import (
    LogoutView,
    PasswordResetCompleteView,
    PasswordResetConfirmView,
    PasswordResetDoneView,
    PasswordResetView,
)
from django.urls import path
from .views import MemberLoginView, create_support_ticket, dashboard, join_cycle, mark_notification_read, register

urlpatterns = [
    path("register/", register, name="member-register"),
    path("login/", MemberLoginView.as_view(), name="member-login"),
    path("logout/", LogoutView.as_view(), name="member-logout"),
    path("password-reset/", PasswordResetView.as_view(template_name="core/password_reset.html"), name="password-reset"),
    path("password-reset/done/", PasswordResetDoneView.as_view(template_name="core/password_reset_done.html"), name="password_reset_done"),
    path("password-reset/confirm/<uidb64>/<token>/", PasswordResetConfirmView.as_view(template_name="core/password_reset_confirm.html"), name="password_reset_confirm"),
    path("password-reset/complete/", PasswordResetCompleteView.as_view(template_name="core/password_reset_complete.html"), name="password_reset_complete"),
    path("dashboard/", dashboard, name="member-dashboard"),
    path("cycles/<model_id:cycle_id>/join/", join_cycle, name="join-cycle"),
    path("support/", create_support_ticket, name="support-ticket"),
    path("notifications/<model_id:notification_id>/read/", mark_notification_read, name="notification-read"),
]
