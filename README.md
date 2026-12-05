# ConnectMyCoach (MVP)

A marketplace where DMV families find, book and pay NCAA Division I soccer players for private youth training.
Built from *ConnectMyCoach Website Spec* (features F-01 to F-24) as a Django 5.2 app with server-rendered pages.

## Run it locally

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt          # psycopg is only needed for PostgreSQL; skip it locally if it fails
python manage.py migrate
python manage.py seed_demo               # fictional demo data; add --reset to wipe and reload
python manage.py runserver
```

Open http://localhost:8000. Every demo login uses the password **`demo-pass-2026`**:

| Role | Email | What to try |
|---|---|---|
| Parent | `parent@example.com` | Book a session, use the 4-session pack, cancel, message a coach, leave a review |
| Coach (approved) | `maya.okafor@example.com` | Dashboard, availability, rates, packages, reply to reviews, mark sessions complete |
| Coach (applying) | `coach@example.com` | Application checklist waiting for owner approval |
| Owner | `owner@example.com` | Admin area at `/owner/`. Needs a 6-digit code: `seed_demo` prints the authenticator key and the current code |

Test cards (simulated payments): `4242 4242 4242 4242` succeeds, `4000 0000 0000 0002` is declined; any future expiry and CVC.

In development every email and text is printed to the terminal and recorded in the outbox: see **Dev: email outbox** in the footer, or **Owner > Notifications**.

Run the tests (37 acceptance tests covering booking, double-booking, the cancellation table, packages, masking, reviews, search and owner access):

```bash
python manage.py test tests
```

## What's in the box

| Spec | Where |
|---|---|
| F-01 Accounts, email verification, password reset, 30-day sessions, owner two-step login | `accounts/` |
| F-02 Owner "view as" (read-only, logged) | `owner/views.py`, `core/middleware.py` |
| F-03 Home page, mission, founders, featured coaches | `core/`, editable in **Owner > Site content** |
| F-04 Coach profiles (first name + last initial, never contact details) | `coaches/` |
| F-05 Weekly hours, blocked dates, notice, buffer, Google Calendar, add-to-calendar | `coaches/`, `bookings/slots.py`, `coaches/gcal.py` |
| F-06 Booking in 3 steps, instant book or request-to-book (12h), dashboards | `bookings/views.py`, `bookings/services.py` |
| F-07 Payments, platform fee, payouts after completion, refunds, ledger | `bookings/payments.py`, `PaymentTransaction` |
| F-08 Search by ZIP/city/location with all filters and sorts; "New" coaches not ranked last | `coaches/search.py` |
| F-09 Reviews (completed sessions, once, 14 days), coach replies, owner hide/restore | `bookings/services.py`, `owner/` |
| F-10 Owner area: every list searchable, filterable, CSV export; notes; activity; audit log | `owner/` |
| F-12 / F-13 Background checks, renewal and expiry, application checklist, F-1 visa block | `coaches/models.py`, owner coach page |
| F-14 Waivers per player and version (time and IP); medical notes visible to the coach only around a session | `accounts/`, `bookings/` |
| F-15 Cancellation table, weather, satisfaction credit, reschedule proposals | `bookings/services.py` |
| F-16 Messaging with contact details masked until the first confirmed booking | `messaging/` |
| F-17 Email and SMS notifications (SMS opt-in, STOP) | `core/notify.py` |
| F-18 Complete / no-show, auto-complete after 48h, 48h issue window pauses payout | `bookings/jobs.py` |
| F-19 Packages (sizes, expiry, discount cap, any-player packs, refunds, moving coaches) | `coaches/`, `bookings/` |
| F-20 Mobile from 360px, 44px tap targets | `static/css/site.css` |
| F-21 No under-13 or child logins, birth year only, encrypted medical notes, export and delete | `accounts/`, `core/crypto.py` |
| F-22 Weekly and monthly analytics; Plausible on public pages only | `owner/analytics.py` |
| F-23 Legal pages with versioned acceptance; a new version forces re-acceptance | `core/` |
| F-24 Report a concern, report queue, one-click coach suspension, FAQ | `core/`, `owner/` |

All times are US Eastern. Two bookings for the same coach can never overlap: each booking takes a lock on the coach inside one transaction and re-checks availability, minimum notice and buffer.

## What is simulated, and what's left before launch

| Item | Status now | To go live |
|---|---|---|
| **Stripe payments and Connect payouts** | `SimulatedGateway` behaves like Stripe test mode and writes the same ledger entries. `StripeGateway` in `bookings/payments.py` is an outline only. | Finish `StripeGateway` (PaymentIntents with manual capture for requests, Connect Express onboarding, transfers, refunds, webhooks) and switch the card form to Stripe.js / Payment Element so card numbers never reach the server. |
| **Google sign-in** (F-01) | Not built. | Needs a Google OAuth client; `django-allauth` is the usual route. |
| **Google Calendar** (F-05) | OAuth, free/busy read and event write are written in `coaches/gcal.py` but untested against Google. | Set `GOOGLE_CLIENT_ID`/`SECRET`, add the redirect URI `https://<site>/coach/calendar/callback/`, and test with a real account. |
| **Text messages** | Recorded in the outbox; sent through Twilio only if Twilio settings are present (untested). | Twilio account, A2P 10DLC registration, and an inbound webhook for STOP. |
| **Email** | Console in development. | Any SMTP provider (settings in `.env.example`). |
| **Background checks** | The owner enters status and dates by hand, as the spec describes. | Optional Checkr integration later. |
| **Legal texts** | Placeholders marked for lawyer review. | Replace in **Owner > Site content**; saving as a new version asks everyone to accept again. |
| **Founders, mission, hero copy** | Placeholder founders. | Edit in **Owner > Site content**. |

Defaults chosen where the spec left a choice (all changeable in **Owner > Settings**): 20% booking fee added on top of the coach's price, instant book on, free cancellation up to 24 hours, packs of 4/8/12 with 90-day expiry and up to 25% discount, service area of DC, nearby Maryland and Northern Virginia ZIP prefixes (200–212, 214, 217, 220–223).

## Deploying

Any host that runs Python works (Render, Railway, Fly.io, a VPS). You need PostgreSQL, a persistent disk for uploads, and a scheduler.

1. Set the environment variables from `.env.example` (`DEBUG=0`, `SECRET_KEY`, `DATABASE_URL`, `FIELD_ENCRYPTION_KEY`, `ALLOWED_HOSTS`, `SITE_URL`, email). The app refuses to start with DEBUG off if the secret key or encryption key is missing, or if payments are simulated without `ALLOW_SIMULATED_PAYMENTS=1`.
2. Build: `pip install -r requirements.txt && python manage.py collectstatic --noinput && python manage.py migrate`
3. Start: `gunicorn config.wsgi --workers 3`
4. Schedule `python manage.py run_jobs` **every 5 minutes**. It expires unanswered requests, sends 24-hour reminders, auto-completes sessions, releases payouts, warns about expiring background checks and syncs Google calendars. (The owner dashboard also has a **Run scheduled jobs now** button.)
5. Create the first owner: `python manage.py createsuperuser`, then log in; the site walks you through setting up the authenticator app. Add more owners in **Owner > Owners**.

Never run `seed_demo` on a live database: it creates logins with a known password.

## Project layout

```
config/      settings and URLs
core/        home and content pages, legal, reports, notifications, audit log, middleware, ZIP data
accounts/    users, families, players, waivers, sign-up and login
coaches/     coach profiles, availability, fields, packages, search, Google Calendar
bookings/    booking engine, pricing, payments, cancellations, reviews, scheduled jobs
messaging/   parent and coach conversations with contact masking
owner/       admin area, analytics, CSV exports
templates/   pages; static/ holds the single stylesheet and a small script
tests/       acceptance tests
```
