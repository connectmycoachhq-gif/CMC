from django.urls import path

from . import views

app_name = "messaging"

urlpatterns = [
    path("messages/", views.inbox, name="inbox"),
    path("messages/<int:pk>/", views.thread, name="thread"),
    path("messages/<int:pk>/send/", views.post, name="post"),
    path("messages/new/<slug:slug>/", views.start, name="start"),
    path("messages/mentor/<slug:slug>/", views.start_mentor, name="start_mentor"),
]
