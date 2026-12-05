from django.conf import settings
from django.db import models
from django.urls import reverse


class Thread(models.Model):
    """A conversation between a parent account and a coach (F-16). Players never message."""

    family = models.ForeignKey("accounts.FamilyProfile", on_delete=models.CASCADE, related_name="threads")
    coach = models.ForeignKey("coaches.CoachProfile", on_delete=models.CASCADE, related_name="threads")
    created_at = models.DateTimeField(auto_now_add=True)
    last_message_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = [("family", "coach")]
        ordering = ["-last_message_at"]

    def __str__(self):
        return f"{self.family} and {self.coach}"

    def get_absolute_url(self):
        return reverse("messaging:thread", args=[self.pk])

    @property
    def has_confirmed_booking(self):
        from bookings.models import Booking

        return Booking.objects.filter(
            family=self.family, coach=self.coach, confirmed_at__isnull=False
        ).exists()


class Message(models.Model):
    thread = models.ForeignKey(Thread, on_delete=models.CASCADE, related_name="messages")
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    body = models.TextField(max_length=2000)
    contained_contact_info = models.BooleanField(default=False)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
