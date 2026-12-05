from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from coaches.models import CoachProfile
from core.decorators import role_required
from core.notify import notify, url

from .masking import REMINDER, mask
from .models import Message, Thread


def _threads_for(user):
    if user.is_family:
        return Thread.objects.filter(family=user.family)
    if user.is_coach:
        return Thread.objects.filter(coach=user.coach)
    return Thread.objects.none()


@login_required
def inbox(request):
    threads = _threads_for(request.user).select_related("family__user", "coach__user").order_by("-last_message_at")
    rows = []
    for t in threads:
        last = t.messages.last()
        unread = t.messages.filter(read_at__isnull=True).exclude(sender=request.user).count()
        rows.append({"t": t, "last": last, "unread": unread})
    return render(request, "messaging/inbox.html", {"rows": rows})


@login_required
def thread(request, pk):
    t = get_object_or_404(_threads_for(request.user), pk=pk)
    unlocked = t.has_confirmed_booking
    if not request.viewing_as:
        t.messages.filter(read_at__isnull=True).exclude(sender=request.user).update(read_at=timezone.now())
    msgs = []
    for m in t.messages.select_related("sender"):
        body = m.body if unlocked else mask(m.body)[0]
        msgs.append({"m": m, "body": body, "mine": m.sender_id == request.user.pk})
    other = t.coach if request.user.is_family else t.family.user
    return render(request, "messaging/thread.html", {"t": t, "msgs": msgs, "unlocked": unlocked, "reminder": REMINDER, "other": other})


@role_required("family")
def start(request, slug):
    """F-16: a parent can message a coach before booking."""
    coach = get_object_or_404(CoachProfile, slug=slug)
    if not coach.is_public:
        raise Http404
    t, _ = Thread.objects.get_or_create(family=request.user.family, coach=coach)
    return redirect(t.get_absolute_url())


@login_required
@require_POST
def post(request, pk):
    t = get_object_or_404(_threads_for(request.user), pk=pk)
    body = request.POST.get("body", "").strip()[:2000]
    if not body:
        return redirect(t.get_absolute_url())
    if request.user.is_suspended:
        messages.error(request, "Your account is on hold, so you can't send messages.")
        return redirect(t.get_absolute_url())
    unlocked = t.has_confirmed_booking
    masked, was_masked = mask(body)
    Message.objects.create(thread=t, sender=request.user, body=body, contained_contact_info=was_masked)
    t.last_message_at = timezone.now()
    t.save(update_fields=["last_message_at"])
    if was_masked and not unlocked:
        messages.warning(request, "We hid contact details or payment links in your message. " + REMINDER)
    recipient = t.coach.user if request.user.is_family else t.family.user
    preview = (body if unlocked else masked)[:300]
    notify(recipient, "new_message", f"New message from {request.user.public_name}",
           f"{request.user.public_name} wrote:\n\n“{preview}”\n\nReply on ConnectMyCoach: {url(t.get_absolute_url())}")
    return redirect(t.get_absolute_url() + "#latest")
