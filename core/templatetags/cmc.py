from django import template
from django.utils import timezone
from django.utils.html import format_html
from django.utils.safestring import mark_safe

register = template.Library()


@register.filter
def money(cents):
    """2500 -> $25, 2550 -> $25.50"""
    if cents is None or cents == "":
        return "-"
    cents = int(cents)
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    if cents % 100 == 0:
        return f"{sign}${cents // 100:,}"
    return f"{sign}${cents / 100:,.2f}"


@register.filter
def stars(value):
    """Star string for an average rating, e.g. 4.6 -> ★★★★★ with partial rounding."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return ""
    full = int(round(v))
    return "★" * full + "☆" * (5 - full)


@register.simple_tag
def rating_badge(coach):
    if not coach.rating_count:
        return format_html('<span class="badge badge-new">New</span>')
    return format_html(
        '<span class="rating" aria-label="Rated {} out of 5 from {} reviews"><span class="star" aria-hidden="true">★</span> {} <span class="muted">({})</span></span>',
        f"{coach.rating_avg:.1f}", coach.rating_count, f"{coach.rating_avg:.1f}", coach.rating_count,
    )


@register.filter
def et(dt, fmt="D, M j · g:i A"):
    """Show any datetime in US Eastern."""
    if not dt:
        return ""
    from django.utils.dateformat import format as dformat

    return dformat(timezone.localtime(dt), fmt)


@register.filter
def get_item(d, key):
    try:
        return d.get(key)
    except AttributeError:
        return None


@register.filter
def hours_until(dt):
    if not dt:
        return None
    return (dt - timezone.now()).total_seconds() / 3600


@register.inclusion_tag("core/_avatar.html")
def avatar(coach, size="md"):
    return {"coach": coach, "size": size}


@register.simple_tag(takes_context=True)
def active(context, prefix):
    path = context["request"].path
    return "is-active" if path.startswith(prefix) else ""


@register.filter
def linebreaks_list(text):
    return [line for line in (text or "").splitlines() if line.strip()]


@register.filter
def dollars(cents):
    """Cents as a plain dollar amount for form inputs: 7500 -> 75.00"""
    try:
        return f"{int(cents) / 100:.2f}"
    except (TypeError, ValueError):
        return ""
