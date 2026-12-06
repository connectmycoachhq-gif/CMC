# ConnectMyCoach (MVP)

A marketplace where DMV families find, book and pay NCAA Division I soccer players for private youth training,
plus a **Mentorship** marketplace (live video sessions and film reviews with current and former college players)
and an **Our Story** page for the founders and mission.
Built from *ConnectMyCoach Website Spec* (features F-01 to F-24) and the Mentorship and Founders & Mission feature specs,
as a Django 5.2 app with server-rendered pages.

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
| Mentor (approved) | `kayla.brooks@example.com` | Mentor dashboard at `/mentor/`: services and prices, calendar, bookings, film to review, earnings, reviews |
| Mentor (applying) | `mentor.applicant@example.com` | A pending mentor application |
| Owner | `owner@example.com` | Admin area at `/owner/`. Needs a 6-digit code: `seed_demo` prints the authenticator key and the current code |

The parent account also has mentorship history: a past session with written feedback, a film review in progress, an upcoming
session, saved mentors and a development plan (**Mentorship > My Mentorship**). The six demo mentors are fictional.

Test cards (simulated payments): `4242 4242 4242 4242` succeeds, `4000 0000 0000 0002` is declined; any future expiry and CVC.

In development every email and text is printed to the terminal and recorded in the outbox: see **Dev: email outbox** in the footer, or **Owner > Notifications**.

Run the tests (73 tests: the 37 original acceptance tests covering booking, double-booking, the cancellation table, packages, masking,
reviews, search and owner access, plus 36 mentorship and Our Story tests covering the whole mentor journey, commission and refunds,
payment failures, double booking, time zones, cancellation and rescheduling, film uploads, disputes, scheduled jobs and who can see what):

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

### Mentorship

| Feature | Where |
|---|---|
| Landing page, mentor search with filters (division, school, position, category, price, rating, availability, time zone) | `/mentorship/`, `/mentorship/mentors/`, `mentorship/views.py` |
| Mentor profiles, 30/60-minute live sessions, specialized and film-review packages with prices set by each mentor | `mentorship/models.py` (`MentorProfile`, `MentorPackage`) |
| Mentor application (pending, approved, rejected, suspended), playing-history and background check verification | `/mentorship/apply/`, **Owner > Mentors** |
| Booking with time zones, minimum notice, buffers, blocked dates; no double booking, even for a coach who is also a mentor | `mentorship/slots.py`, `mentorship/services.py` |
| Commission (owner sets 25–30%, default 30%) worked out on the server and stored on each booking; card processing fees recorded separately | `mentorship/pricing.py`, **Owner > Revenue and commission** |
| Payments, refunds by cancellation policy, mentor payouts only after the payment provider confirms, reversals after payout | `mentorship/services.py`, `PaymentTransaction` ledger |
| Video meetings: each mentor's own private room link, or a Zoom meeting per booking; only participants see it | `mentorship/meetings.py` |
| Footage uploads (type and size checked, private storage, served only to the family and their mentor) and private links | `mentorship/uploads.py` |
| Written feedback with timestamps, action items, My Development, reviews only after a completed booking | `mentorship/` |
| Family dashboard (upcoming, past, my mentors, my submissions, my development), mentor dashboard, owner bookings, disputes and analytics | `/mentorship/my/`, `/mentor/`, `/owner/mentorship/` |
| College pathway disclaimer: guidance is never a promise of recruitment, admission, scholarships or a roster spot | category text, booking pages, Mentor Agreement |

### Our Story

`/our-story/` (linked in the main menu, footer and home page) is built entirely from the database: every section, list and founder card is
edited in **Owner > Our Story and pages**. The page copy is the text you supplied. The two founder cards are **placeholders** marked
"[Founder name]" with a "Placeholder" badge; nothing about the founders was invented. Placeholder founders never appear on the home page.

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
| **Founders** | Two placeholder cards on Our Story. | Add each founder's real name, title, photo, biography, soccer background, education and links in **Owner > Our Story and pages > Founders**, then delete or unpublish the placeholders. Hero copy is in **Owner > Site content**. |
| **Mentor payouts (Stripe Connect)** | Simulated: "Connect payouts" on the mentor's Earnings page creates a fake connected account, and transfers and reversals are written to the ledger. | A Stripe account with Connect enabled; finish `StripeGateway.create_connected_account` / `transfer` / `reverse_transfer` with Connect Express onboarding links. |
| **Stripe webhook** | `/mentorship/webhooks/stripe/` is built and returns 503 until configured. It confirms or fails payments by booking reference and is safe against Stripe's retries. | Set `STRIPE_WEBHOOK_SECRET`, `pip install stripe`, and add the endpoint in the Stripe dashboard for `payment_intent.succeeded` and `payment_intent.payment_failed`. |
| **Video meetings** | `MEETING_PROVIDER=mentor_link` (default): each mentor saves their own private Zoom/Meet/Teams room link in their calendar settings. | For a separate Zoom meeting per booking, set `MEETING_PROVIDER=zoom` and `ZOOM_ACCOUNT_ID`, `ZOOM_CLIENT_ID`, `ZOOM_CLIENT_SECRET` from a Zoom Server-to-Server OAuth app (scope `meeting:write:admin`). |
| **Mentor Agreement** | Placeholder text marked for lawyer review. | Replace in **Owner > Site content > Legal**. |
| **Footage storage** | Uploads go to `PRIVATE_MEDIA_ROOT` on the server disk (250 MB limit, changeable by the owner). | Keep a persistent disk, or move private files to S3-style storage with signed links for large volumes. |

Defaults chosen where the spec left a choice (all changeable in **Owner > Settings**): 20% booking fee added on top of the coach's price, instant book on, free cancellation up to 24 hours, packs of 4/8/12 with 90-day expiry and up to 25% discount, service area of DC, nearby Maryland and Northern Virginia ZIP prefixes (200–212, 214, 217, 220–223).

## Deploying

Any host that runs Python works (Render, Railway, Fly.io, a VPS). You need PostgreSQL, a persistent disk for uploads, and a scheduler.

1. Set the environment variables from `.env.example` (`DEBUG=0`, `SECRET_KEY`, `DATABASE_URL`, `FIELD_ENCRYPTION_KEY`, `ALLOWED_HOSTS`, `SITE_URL`, email). The app refuses to start with DEBUG off if the secret key or encryption key is missing, or if payments are simulated without `ALLOW_SIMULATED_PAYMENTS=1`.
2. Build: `pip install -r requirements.txt && python manage.py collectstatic --noinput && python manage.py migrate`
3. Start: `gunicorn config.wsgi --workers 3`
4. Schedule `python manage.py run_jobs` **every 5 minutes**. It expires unanswered requests and unpaid holds, sends 24-hour reminders, auto-completes sessions, releases coach and mentor payouts, warns about expiring background checks and syncs Google calendars. (The owner dashboard also has a **Run scheduled jobs now** button.)
5. Create the first owner: `python manage.py createsuperuser`, then log in; the site walks you through setting up the authenticator app. Add more owners in **Owner > Owners**.

Never run `seed_demo` on a live database: it creates logins with a known password.

## Project layout

```
config/      settings and URLs
core/        home and content pages, legal, reports, notifications, audit log, middleware, ZIP data
accounts/    users, families, players, waivers, sign-up and login
coaches/     coach profiles, availability, fields, packages, search, Google Calendar
bookings/    booking engine, pricing, payments, cancellations, reviews, scheduled jobs
messaging/   parent, coach and mentor conversations with contact masking
mentorship/  mentor marketplace: profiles, packages, booking, pricing, uploads, feedback, payouts, jobs, demo data
owner/       admin area, analytics, CSV exports
templates/   pages; static/ holds the single stylesheet and a small script
tests/       acceptance tests
```
