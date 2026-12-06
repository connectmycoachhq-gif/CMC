from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

from accounts.models import LegalAcceptance
from bookings.models import Booking
from coaches.models import CoachProfile
from coaches.search import public_coaches
from mentorship.models import MentorProfile, MentorshipBooking
from messaging.models import Thread

from .audit import client_ip
from .middleware import pending_documents
from .models import FAQ, ConcernReport, Founder, LegalDocument, Notification
from .notify import notify_owners, send_plain_email, url


def home(request):
    featured = [c for c in public_coaches().filter(is_featured=True).order_by("featured_order")][:6]
    if len(featured) < 3:
        extra = [c for c in public_coaches().order_by("-rating_avg")[:6] if c not in featured]
        featured = (featured + extra)[:6]
    return render(request, "core/home.html", {"featured": featured,
                                              "founders": Founder.objects.filter(is_published=True, is_placeholder=False)})


def how_it_works(request):
    return render(request, "core/how_it_works.html", {"faqs": FAQ.objects.filter(audience="family")[:4]})


def become_coach(request):
    return render(request, "core/become_coach.html", {"faqs": FAQ.objects.filter(audience="coach")})


def about(request):
    return redirect("core:our_story", permanent=True)


def our_story(request):
    """Founders and Our Mission. Every word comes from the database (Owner > Our Story and pages)."""
    from .models import StorySection

    secs = list(StorySection.objects.filter(page="story", is_published=True).prefetch_related("items"))
    by_key = {s.key: s for s in secs}
    founders = list(Founder.objects.filter(is_published=True))
    return render(request, "core/our_story.html", {
        "sec": by_key, "nav": [s for s in secs if s.key != "hero"],
        "founders": founders, "has_placeholders": any(f.is_placeholder for f in founders),
    })


def faq(request):
    return render(request, "core/faq.html", {"family": FAQ.objects.filter(audience="family"), "coach": FAQ.objects.filter(audience="coach")})


def legal(request, slug):
    doc = get_object_or_404(LegalDocument, slug=slug)
    return render(request, "core/legal.html", {"doc": doc, "docs": LegalDocument.objects.exclude(kind="waiver")})


@login_required
def legal_updates(request):
    """F-23: a new version prompts re-acceptance."""
    docs = pending_documents(request.user)
    nxt = request.GET.get("next") or request.POST.get("next") or reverse("core:dashboard")
    if not url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        nxt = reverse("core:dashboard")
    if not docs:
        return redirect(nxt)
    if request.method == "POST":
        if request.POST.get("accept"):
            for d in docs:
                LegalAcceptance.objects.create(user=request.user, document_slug=d.slug, version=d.version, ip_address=client_ip(request))
            messages.success(request, "Thanks. You're all set.")
            return redirect(nxt)
        messages.error(request, "Please tick the box to accept the updated documents.")
    return render(request, "core/legal_updates.html", {"docs": docs, "next": nxt})


class ReportForm(forms.ModelForm):
    class Meta:
        model = ConcernReport
        fields = ["name", "email", "category", "description"]
        labels = {"category": "What is this about?", "description": "Tell us what happened"}
        widgets = {"description": forms.Textarea(attrs={"rows": 5})}


def report(request):
    """F-24: one obvious place to report a concern or get help."""
    u = request.user if request.user.is_authenticated else None
    initial = {"name": u.get_full_name(), "email": u.email} if u else {}
    ctx = {}
    booking = coach = thread = mentor = mbooking = None
    if request.GET.get("booking", "").isdigit() and u and (u.is_family or u.is_coach):
        booking = Booking.objects.filter(pk=request.GET["booking"]).filter(
            **({"family__user": u} if u.is_family else {"coach__user": u})).first()
        initial["category"] = "booking"
    if request.GET.get("mbooking") and u and (u.is_family or u.is_mentor or u.mentor_profile):
        mbooking = MentorshipBooking.objects.filter(reference=request.GET["mbooking"]).filter(
            Q(family__user=u) | Q(mentor__user=u)).select_related("mentor").first()
        initial["category"] = "booking"
    if request.GET.get("coach"):
        key = request.GET["coach"]
        coach = (CoachProfile.objects.filter(user__athlete__public_ref=key[2:]) if key.startswith("p-") else CoachProfile.objects.filter(slug=key)).first()
        initial["category"] = "safety"
    if request.GET.get("mentor"):
        key = request.GET["mentor"]
        mentor = (MentorProfile.objects.filter(user__athlete__public_ref=key[2:]) if key.startswith("p-") else MentorProfile.objects.filter(slug=key)).first()
        initial["category"] = "safety"
    if request.GET.get("thread", "").isdigit() and u:
        thread = Thread.objects.filter(pk=request.GET["thread"]).filter(
            Q(family__user=u) | Q(coach__user=u) | Q(mentor__user=u)).first()
        initial["category"] = "conduct"
    form = ReportForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        r = form.save(commit=False)
        r.reporter = u
        r.booking, r.about_coach, r.thread = booking, coach or (booking.coach if booking else thread.coach if thread else None), thread
        r.mentorship_booking = mbooking
        r.about_mentor = mentor or (mbooking.mentor if mbooking else thread.mentor if thread else None)
        r.save()
        prefix = "URGENT: " if r.is_urgent else ""
        notify_owners("report_filed", f"{prefix}New report: {r.get_category_display()}",
                      f"From {r.name} <{r.email}>\n\n{r.description}\n\nOpen: {url(f'/owner/reports/{r.pk}/')}")
        send_plain_email(r.email, "We received your message",
                         "Thanks for getting in touch. A member of our team will reply within 1 business day"
                         + (", and sooner for safety concerns" if r.is_urgent else "") + ".\n\nIf a child is in immediate danger, call 911.", user=u)
        messages.success(request, "Thanks. We've received your report and will reply within 1 business day.")
        return redirect("core:home")
    ctx.update(form=form, booking=booking, coach=coach, thread=thread, mentor=mentor, mbooking=mbooking)
    return render(request, "core/report.html", ctx)


@login_required
def dashboard(request):
    u = request.user
    if u.is_owner and not getattr(request, "viewing_as", False):
        return redirect("owner:dashboard")
    if u.is_mentor:
        return redirect("mentorship:mentor_home")
    if u.is_coach:
        from coaches.views import coach_dashboard

        return coach_dashboard(request)
    from bookings.views import family_dashboard

    return family_dashboard(request)


def dev_outbox(request):
    """Development only: see the emails and texts the site would send."""
    if not settings.DEBUG:
        raise Http404
    return render(request, "core/dev_outbox.html", {"items": Notification.objects.all()[:100]})
