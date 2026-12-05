from django.urls import path

from . import views

app_name = "bookings"

urlpatterns = [
    path("book/<slug:slug>/", views.book_details, name="details"),
    path("book/<slug:slug>/review/", views.book_review, name="review"),
    path("bookings/<int:pk>/", views.detail, name="detail"),
    path("bookings/<int:pk>/calendar.ics", views.ics, name="ics"),
    path("bookings/<int:pk>/<str:name>/", views.action, name="action"),
    path("packages/", views.my_packages, name="packages"),
    path("packages/<int:pk>/choose/", views.package_choice, name="package_choice"),
]
