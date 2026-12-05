from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect


def role_required(*roles):
    """Role check on every page (security requirement): families never reach coach or owner pages."""

    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(request, *args, **kwargs):
            if request.user.role not in roles:
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return wrapped

    return decorator


def owner_required(view):
    """Only owner accounts that passed two-step verification can open the admin area (F-01, F-10)."""

    @wraps(view)
    @login_required
    def wrapped(request, *args, **kwargs):
        if getattr(request, "viewing_as", False):
            messages.info(request, "Stop viewing as this person to return to the owner area.")
            return redirect("core:dashboard")
        if not request.user.is_owner or not request.session.get("mfa_verified"):
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapped


def verified_email_required(view):
    @wraps(view)
    @login_required
    def wrapped(request, *args, **kwargs):
        if not request.user.email_verified:
            messages.warning(request, "Please confirm your email address first. We sent you a link.")
            return redirect("accounts:verify_needed")
        return view(request, *args, **kwargs)

    return wrapped
