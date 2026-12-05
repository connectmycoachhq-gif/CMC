from django.contrib import messages
from django.contrib.auth import get_user_model, logout
from django.shortcuts import redirect
from django.urls import reverse

from .models import LegalDocument

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


class ViewAsMiddleware:
    """F-02: an owner can view the site as any family or coach. Read-only and logged."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.viewing_as = False
        target_id = request.session.get("view_as_user_id") if hasattr(request, "session") else None
        if target_id and request.user.is_authenticated and request.user.is_owner and request.session.get("mfa_verified"):
            stop_url = reverse("owner:view_as_stop")
            if request.path == stop_url:
                return self.get_response(request)
            target = get_user_model().objects.filter(pk=target_id).first()
            if target:
                request.real_user = request.user
                request.user = target
                request.viewing_as = True
                if request.method not in SAFE_METHODS:
                    messages.error(request, "Viewing as someone is read-only. Nothing was changed.")
                    return redirect(request.META.get("HTTP_REFERER") or "core:dashboard")
        return self.get_response(request)


class SuspendedUserMiddleware:
    """Suspended or deleted accounts are signed out with a plain-English message."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        if user.is_authenticated and not getattr(request, "viewing_as", False) and (user.deleted_at or not user.is_active):
            logout(request)
            messages.error(request, "This account is closed. Contact us if you think this is a mistake.")
            return redirect("core:home")
        return self.get_response(request)


class LegalAcceptanceMiddleware:
    """F-23: when a required policy gets a new version, people accept it before continuing."""

    EXEMPT_PREFIXES = ("/legal/", "/static/", "/media/", "/logout", "/login", "/dev/", "/owner/view-as/stop")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        if (
            user.is_authenticated
            and not getattr(request, "viewing_as", False)
            and request.method in SAFE_METHODS
            and not request.path.startswith(self.EXEMPT_PREFIXES)
            and pending_documents(user)
        ):
            return redirect(f"{reverse('core:legal_updates')}?next={request.get_full_path()}")
        return self.get_response(request)


def required_documents_for(user):
    audiences = ["all", user.role]
    return LegalDocument.objects.filter(requires_acceptance=True, audience__in=audiences).exclude(kind="waiver")


def pending_documents(user):
    if user.is_owner:
        return []
    accepted = {(a.document_slug, a.version) for a in user.legal_acceptances.all()}
    return [d for d in required_documents_for(user) if (d.slug, d.version) not in accepted]
