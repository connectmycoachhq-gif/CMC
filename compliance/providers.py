"""Screening providers (F-12): Stripe Identity for photo ID and age, Checkr or Sterling for background checks.

Both run in "simulated" mode until the accounts exist. Simulated mode never contacts anyone: an ID check passes
at once, and a background check stays "in progress" until the owner records the result on the player's page
(standing in for the provider's webhook).

What you need to configure before launch
----------------------------------------
Stripe Identity (IDENTITY_BACKEND=stripe):
  - Enable Identity in the Stripe dashboard (same STRIPE_SECRET_KEY as payments).
  - Implement StripeIdentity below: stripe.identity.VerificationSession.create(type="document",
    options={"document": {"require_matching_selfie": True}}, metadata={"athlete": pk}, return_url=...) and send the
    player to session.url. Read the result from the identity.verification_session.verified webhook and confirm the
    player is 18+ from verified_outputs.dob (request it with expand=["verified_outputs"]).
Checkr (BACKGROUND_BACKEND=checkr, CHECKR_API_KEY, CHECKR_PACKAGE) or Sterling (BACKGROUND_BACKEND=sterling,
STERLING_CLIENT_ID, STERLING_CLIENT_SECRET):
  - Sign the provider's FCRA end-user agreement and choose a package that includes county criminal and the national
    sex-offender registry search.
  - Implement create_candidate / order_report below and a webhook view for report.completed that calls
    compliance.services.record_background_result(athlete, "clear" | "consider", report_ref).
  - Counsel to review the disclosure, consent and adverse-action texts (Owner > Site content).
"""
import secrets

from django.conf import settings


class ProviderNotConfigured(Exception):
    pass


class SimulatedIdentity:
    name = "simulated"
    label = "Stripe Identity (test mode)"

    def start(self, athlete, return_url):
        """Returns (session_ref, redirect_url or None). Simulated: verified at once."""
        return f"vs_sim_{secrets.token_hex(6)}", None

    def result(self, session_ref):
        return {"status": "verified", "is_18_plus": True}


class StripeIdentity(SimulatedIdentity):
    name = "stripe"
    label = "Stripe Identity"

    def __init__(self):
        raise ProviderNotConfigured("Stripe Identity is not wired up yet: set IDENTITY_BACKEND=simulated or finish StripeIdentity "
                                    "in compliance/providers.py.")


class SimulatedBackground:
    name = "simulated"

    def __init__(self, provider="checkr"):
        self.provider = provider

    @property
    def label(self):
        return f"{dict(checkr='Checkr', sterling='Sterling').get(self.provider, self.provider)} (test mode)"

    def create_candidate(self, athlete):
        return f"cand_sim_{secrets.token_hex(5)}"

    def order_report(self, candidate_ref):
        """Orders the check. The result arrives later (the provider's webhook; the owner page in test mode)."""
        return f"rpt_sim_{secrets.token_hex(5)}"


class CheckrBackground(SimulatedBackground):
    name = "checkr"

    def __init__(self, provider="checkr"):
        if not settings.CHECKR_API_KEY or not settings.CHECKR_PACKAGE:
            raise ProviderNotConfigured("Checkr is not configured: set CHECKR_API_KEY and CHECKR_PACKAGE.")
        raise ProviderNotConfigured("The Checkr adapter is an outline: implement it in compliance/providers.py.")


class SterlingBackground(SimulatedBackground):
    name = "sterling"

    def __init__(self, provider="sterling"):
        if not settings.STERLING_CLIENT_ID or not settings.STERLING_CLIENT_SECRET:
            raise ProviderNotConfigured("Sterling is not configured: set STERLING_CLIENT_ID and STERLING_CLIENT_SECRET.")
        raise ProviderNotConfigured("The Sterling adapter is an outline: implement it in compliance/providers.py.")


def get_identity():
    return StripeIdentity() if settings.IDENTITY_BACKEND == "stripe" else SimulatedIdentity()


def get_background(provider="checkr"):
    backend = settings.BACKGROUND_BACKEND
    if backend == "checkr":
        return CheckrBackground()
    if backend == "sterling":
        return SterlingBackground()
    return SimulatedBackground(provider)


def is_simulated():
    return settings.BACKGROUND_BACKEND == "simulated"
