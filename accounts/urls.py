from django.contrib.auth import views as auth_views
from django.urls import path, reverse_lazy

from . import views
from .forms import OutboxPasswordResetForm

app_name = "accounts"

urlpatterns = [
    path("signup/", views.signup, name="signup"),
    path("login/", views.login_view, name="login"),
    path("login/verify/", views.login_2fa, name="login_2fa"),
    path("logout/", views.logout_view, name="logout"),
    path("verify-email/", views.verify_needed, name="verify_needed"),
    path("verify-email/<str:token>/", views.verify_email, name="verify_email"),
    path("password-reset/", auth_views.PasswordResetView.as_view(form_class=OutboxPasswordResetForm,
        template_name="accounts/password_reset.html", email_template_name="emails/password_reset.txt",
        subject_template_name="emails/password_reset_subject.txt",
        success_url=reverse_lazy("accounts:password_reset_done")), name="password_reset"),
    path("password-reset/sent/", auth_views.PasswordResetDoneView.as_view(template_name="accounts/password_reset_done.html"), name="password_reset_done"),
    path("password-reset/<uidb64>/<token>/", auth_views.PasswordResetConfirmView.as_view(
        template_name="accounts/password_reset_confirm.html", success_url=reverse_lazy("accounts:password_reset_complete")), name="password_reset_confirm"),
    path("password-reset/done/", auth_views.PasswordResetCompleteView.as_view(template_name="accounts/password_reset_complete.html"), name="password_reset_complete"),
    path("players/", views.players, name="players"),
    path("players/add/", views.player_edit, name="player_add"),
    path("players/<int:pk>/", views.player_edit, name="player_edit"),
    path("players/<int:pk>/remove/", views.player_remove, name="player_remove"),
    path("account/", views.account, name="account"),
    path("account/export/", views.export_data, name="export"),
    path("account/delete/", views.delete_account, name="delete"),
]
