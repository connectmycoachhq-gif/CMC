from django.urls import path

from . import views

app_name = "core"

urlpatterns = [
    path("", views.home, name="home"),
    path("how-it-works/", views.how_it_works, name="how_it_works"),
    path("become-a-coach/", views.become_coach, name="become_coach"),
    path("about/", views.about, name="about"),
    path("our-story/", views.our_story, name="our_story"),
    path("faq/", views.faq, name="faq"),
    path("contact/", views.report, name="report"),
    path("legal/updates/", views.legal_updates, name="legal_updates"),
    path("legal/<slug:slug>/", views.legal, name="legal"),
    path("dashboard/", views.dashboard, name="dashboard"),
    path("dev/outbox/", views.dev_outbox, name="dev_outbox"),
]
