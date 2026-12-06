from django.urls import path

from . import mentor_views as mv
from . import views

app_name = "mentorship"

urlpatterns = [
    # Public
    path("mentorship/", views.landing, name="landing"),
    path("mentorship/mentors/", views.marketplace, name="marketplace"),
    path("mentorship/mentors/<slug:slug>/", views.profile, name="profile"),
    path("mentorship/mentors/<slug:slug>/favorite/", views.toggle_favorite, name="favorite"),
    path("mentorship/apply/", views.apply, name="apply"),
    # Booking
    path("mentorship/book/<int:package_id>/", views.book, name="book"),
    path("mentorship/plans/", views.my_plans, name="plans"),
    path("mentorship/plans/<str:plan_ref>/book/", views.book, name="plan_book"),
    path("mentorship/bookings/<str:reference>/", views.booking, name="booking"),
    path("mentorship/bookings/<str:reference>/reschedule/", views.reschedule, name="reschedule"),
    path("mentorship/bookings/<str:reference>/feedback/", views.feedback_edit, name="feedback_edit"),
    path("mentorship/bookings/<str:reference>/<slug:action>/", views.booking_action, name="action"),
    path("mentorship/files/footage/<int:pk>/", views.submission_file, name="submission_file"),
    path("mentorship/files/feedback/<int:pk>/", views.feedback_file, name="feedback_file"),
    # Family: My Mentorship
    path("mentorship/my/", views.my_mentorship, name="my"),
    path("mentorship/my/<slug:what>/", views.development, name="development"),
    path("mentorship/my/<slug:what>/<int:pk>/", views.development, name="development_item"),
    # Payment provider
    path("mentorship/webhooks/stripe/", views.stripe_webhook, name="stripe_webhook"),
    # Mentor dashboard
    path("mentor/", mv.home, name="mentor_home"),
    path("mentor/profile/", mv.profile_edit, name="mentor_profile"),
    path("mentor/services/", mv.services_list, name="mentor_services"),
    path("mentor/services/new/", mv.package_edit, name="mentor_package_new"),
    path("mentor/services/<int:pk>/", mv.package_edit, name="mentor_package"),
    path("mentor/services/<int:pk>/toggle/", mv.package_toggle, name="mentor_package_toggle"),
    path("mentor/calendar/", mv.calendar, name="mentor_calendar"),
    path("mentor/bookings/", mv.bookings, name="mentor_bookings"),
    path("mentor/submissions/", mv.submissions, name="mentor_submissions"),
    path("mentor/earnings/", mv.earnings, name="mentor_earnings"),
    path("mentor/earnings/connect/", mv.connect_payouts, name="mentor_connect"),
    path("mentor/reviews/", mv.reviews, name="mentor_reviews"),
]
