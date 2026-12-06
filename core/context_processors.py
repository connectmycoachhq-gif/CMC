from django.conf import settings

from .models import SiteSettings

PRIVATE_PREFIXES = ("/dashboard", "/players", "/account", "/book", "/bookings", "/messages", "/packages", "/coach/", "/owner",
                    "/mentor/", "/mentorship/book", "/mentorship/my", "/mentorship/files", "/mentorship/apply", "/athlete")


def site(request):
    user = request.user
    unread = 0
    if user.is_authenticated and not user.is_owner:
        from messaging.models import Message

        if user.is_family and hasattr(user, "family"):
            unread = Message.objects.filter(thread__family=user.family, read_at__isnull=True).exclude(sender=user).count()
        elif user.is_coach or user.is_mentor:
            from django.db.models import Q

            unread = Message.objects.filter(Q(thread__coach__user=user) | Q(thread__mentor__user=user), read_at__isnull=True).exclude(sender=user).count()
    owner_flags = 0
    if user.is_authenticated and user.is_owner and request.path.startswith("/owner"):
        from messaging.models import Message

        owner_flags = Message.objects.filter(review="open").count()
    # F-22: analytics only on public pages, never on pages with player data.
    is_public_page = not request.path.startswith(PRIVATE_PREFIXES)
    return {
        "site": SiteSettings.get(),
        "unread_messages": unread,
        "owner_flag_count": owner_flags,
        "viewing_as": getattr(request, "viewing_as", False),
        "real_user": getattr(request, "real_user", None),
        "plausible_domain": settings.PLAUSIBLE_DOMAIN if is_public_page else "",
        "debug": settings.DEBUG,
    }
