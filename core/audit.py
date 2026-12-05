"""Audit trail (F-10): every owner action is written with who, what and when."""
from .models import ActivityLog, AuditLog


def client_ip(request):
    if request is None:
        return None
    fwd = request.META.get("HTTP_X_FORWARDED_FOR", "")
    return (fwd.split(",")[0].strip() if fwd else request.META.get("REMOTE_ADDR")) or None


def audit(request, action, target=None, details="", subject_user=None):
    actor = getattr(request, "real_user", None) or getattr(request, "user", None)
    AuditLog.objects.create(
        actor=actor if actor and actor.is_authenticated else None,
        action=action,
        target_type=target.__class__.__name__ if target is not None else "",
        target_id=str(getattr(target, "pk", "") or ""),
        target_label=str(target)[:200] if target is not None else "",
        details=details[:2000],
        ip_address=client_ip(request),
    )
    if subject_user is not None:
        activity(subject_user, f"Owner: {action}" + (f" ({details[:120]})" if details else ""), actor=actor)


def activity(user, verb, actor=None):
    if user is None:
        return
    ActivityLog.objects.create(user=user, actor=actor if actor and getattr(actor, "is_authenticated", False) else None, verb=verb[:200])
