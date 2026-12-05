from django.urls import path

from . import views

app_name = "coaches"

urlpatterns = [
    path("coaches/", views.search_view, name="search"),
    path("coaches/<slug:slug>/", views.profile, name="profile"),
    path("coach/profile/", views.edit_profile, name="edit_profile"),
    path("coach/rates/", views.edit_rates, name="edit_rates"),
    path("coach/fields/", views.edit_fields, name="edit_fields"),
    path("coach/availability/", views.edit_availability, name="edit_availability"),
    path("coach/calendar/connect/", views.gcal_connect, name="gcal_connect"),
    path("coach/calendar/callback/", views.gcal_callback, name="gcal_callback"),
    path("coach/calendar/disconnect/", views.gcal_disconnect, name="gcal_disconnect"),
    path("coach/packages/", views.packages, name="packages"),
    path("coach/payouts/", views.payouts, name="payouts"),
    path("coach/compliance/", views.compliance, name="compliance"),
    path("coach/submit/", views.submit_application, name="submit"),
    path("coach/reviews/<int:pk>/reply/", views.reply_review, name="reply_review"),
]
