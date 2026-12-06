from django.conf import settings
from django.urls import include, path, re_path
from django.views.static import serve

urlpatterns = [
    path("", include("core.urls")),
    path("", include("accounts.urls")),
    path("", include("coaches.urls")),
    path("", include("bookings.urls")),
    path("", include("messaging.urls")),
    path("", include("mentorship.urls")),
    path("", include("compliance.urls")),
    path("owner/", include("owner.urls")),
    # Public uploads (coach photos). Private files live in PRIVATE_MEDIA_ROOT and are only served
    # through the owner area. Move to S3 or similar storage once traffic grows.
    re_path(r"^media/(?P<path>.*)$", serve, {"document_root": settings.MEDIA_ROOT}),
]
