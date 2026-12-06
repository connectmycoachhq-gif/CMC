from django.urls import path

from . import views

app_name = "compliance"

urlpatterns = [
    path("athlete/screening/", views.screening, name="screening"),
    path("athlete/screening/background/", views.background, name="background"),
    path("athlete/nil/", views.nil_page, name="nil"),
    path("athlete/nil/export.csv", views.nil_export, name="nil_export"),
    path("athlete/nil/disclosure/", views.nil_disclosure, name="nil_disclosure"),
    path("athlete/nil/flags/<int:pk>/reported/", views.nil_mark_reported, name="nil_reported"),
]
