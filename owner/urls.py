from django.urls import path

from . import compliance as cv
from . import mentorship as mv
from . import views

app_name = "owner"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("jobs/run/", views.run_jobs, name="run_jobs"),
    path("view-as/<int:user_id>/", views.view_as, name="view_as"),
    path("view-as/stop/", views.view_as_stop, name="view_as_stop"),
    path("families/", views.families, name="families"),
    path("families/<int:pk>/", views.family, name="family"),
    path("players/", views.players, name="players"),
    path("players/<int:pk>/", views.player, name="player"),
    path("coaches/", views.coaches, name="coaches"),
    path("coaches/<int:pk>/", views.coach, name="coach"),
    path("coaches/<int:pk>/files/<str:which>/", views.coach_file, name="coach_file"),
    path("bookings/", views.bookings, name="bookings"),
    path("bookings/<int:pk>/", views.booking, name="booking"),
    path("payments/", views.payments, name="payments"),
    path("packages/", views.packages, name="packages"),
    path("packages/<int:pk>/", views.package, name="package"),
    path("reviews/", views.reviews, name="reviews"),
    path("messages/", views.threads, name="threads"),
    path("messages/flagged/", cv.flagged_messages, name="flagged_messages"),
    path("messages/<int:pk>/", views.thread, name="thread"),
    path("reports/", views.reports, name="reports"),
    path("reports/<int:pk>/", views.report, name="report"),
    path("content/", views.content, name="content"),
    path("content/legal/<int:pk>/", views.edit_legal, name="edit_legal"),
    path("content/<slug:kind>/new/", views.edit_object, name="add_object"),
    path("content/<slug:kind>/<int:pk>/", views.edit_object, name="edit_object"),
    path("settings/", views.site_settings, name="settings"),
    path("audit/", views.audit_log, name="audit"),
    path("outbox/", views.outbox, name="outbox"),
    path("owners/", views.owners, name="owners"),
    # Mentorship marketplace
    path("athletes/", cv.athletes, name="athletes"),
    path("athletes/<int:pk>/", cv.athlete, name="athlete"),
    path("athletes/<int:pk>/files/<str:which>/", cv.athlete_file, name="athlete_file"),
    path("athletes/<int:pk>/nil.csv", cv.athlete_nil_csv, name="athlete_nil_csv"),
    path("athletes/<int:pk>/disclosure/", cv.athlete_disclosure, name="athlete_disclosure"),
    path("nil/", cv.nil_flags, name="nil"),
    path("mentorship/", mv.overview, name="mentorship"),
    path("mentorship/mentors/", mv.mentors, name="mentors"),
    path("mentorship/mentors/<int:pk>/", mv.mentor, name="mentor"),
    path("mentorship/credentials/<int:pk>/", mv.credential_file, name="mentor_credential"),
    path("mentorship/bookings/", mv.bookings, name="mentorship_bookings"),
    path("mentorship/bookings/<str:reference>/", mv.booking, name="mentorship_booking"),
    path("mentorship/transactions/", mv.transactions, name="mentorship_transactions"),
    path("mentorship/plans/", mv.plans, name="mentor_plans"),
    path("mentorship/plans/<str:reference>/", mv.plan, name="mentor_plan"),
    path("mentorship/categories/", mv.categories, name="mentorship_categories"),
    path("mentorship/categories/new/", mv.category, name="mentorship_category_new"),
    path("mentorship/categories/<int:pk>/", mv.category, name="mentorship_category"),
    # Our Story and page copy
    path("story/", mv.story, name="story"),
    path("story/sections/<int:pk>/", mv.story_section, name="story_section"),
    path("story/founders/new/", mv.founder, name="founder_new"),
    path("story/founders/<int:pk>/", mv.founder, name="founder"),
]
