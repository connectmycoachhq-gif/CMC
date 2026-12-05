from django.core.management.base import BaseCommand

from bookings.jobs import run_all


class Command(BaseCommand):
    help = "Run scheduled jobs: request expiry, reminders, auto-complete, payouts, background-check warnings, calendar sync."

    def handle(self, *args, **opts):
        for k, v in run_all().items():
            self.stdout.write(f"{k}: {v}")
