from django.conf import settings
from django.db import models
from django.urls import reverse


class Thread(models.Model):
    """A conversation between a parent account and a coach or a mentor (F-16). Players never message.

    Exactly one of `coach` and `mentor` is set.
    """

    family = models.ForeignKey("accounts.FamilyProfile", on_delete=models.CASCADE, related_name="threads")
    coach = models.ForeignKey("coaches.CoachProfile", null=True, blank=True, on_delete=models.CASCADE, related_name="threads")
    mentor = models.ForeignKey("mentorship.MentorProfile", null=True, blank=True, on_delete=models.CASCADE, related_name="threads")
    created_at = models.DateTimeField(auto_now_add=True)
    last_message_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-last_message_at"]
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(coach__isnull=False, mentor__isnull=True) | models.Q(coach__isnull=True, mentor__isnull=False)),
                name="thread_coach_xor_mentor",
            ),
            models.UniqueConstraint(fields=["family", "coach"], condition=models.Q(coach__isnull=False), name="thread_unique_family_coach"),
            models.UniqueConstraint(fields=["family", "mentor"], condition=models.Q(mentor__isnull=False), name="thread_unique_family_mentor"),
        ]

    def __str__(self):
        return f"{self.family} and {self.coach or self.mentor}"

    def get_absolute_url(self):
        return reverse("messaging:thread", args=[self.pk])

    @property
    def is_mentorship(self):
        return self.mentor_id is not None

    @property
    def counterpart(self):
        """The coach or mentor profile on the other side from the family."""
        return self.mentor if self.mentor_id else self.coach

    @property
    def counterpart_user(self):
        return self.counterpart.user

    @property
    def counterpart_name(self):
        return self.mentor.display_name if self.mentor_id else self.coach.public_name

    @property
    def has_confirmed_booking(self):
        if self.mentor_id:
            from mentorship.models import MentorshipBooking

            return MentorshipBooking.objects.filter(family=self.family, mentor=self.mentor, confirmed_at__isnull=False).exists()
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
