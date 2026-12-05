from django.urls import path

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
]
