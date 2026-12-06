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
| F-04 / F-30 Coach and mentor profiles: named (former players, school-cleared current players) or anonymous credential-only; full identity shown to logged-in parents at booking; never contact details | `coaches/`, `mentorship/`, `compliance/` |
| F-05 Weekly hours, blocked dates, notice, buffer, Google Calendar, add-to-calendar | `coaches/`, `bookings/slots.py`, `coaches/gcal.py` |
| F-06 Booking in 3 steps, instant book or request-to-book (12h), dashboards | `bookings/views.py`, `bookings/services.py` |
| F-07 (Dec 6) Stripe Connect direct charges on each player's own Standard account; the platform fee is the `application_fee_amount`; one all-in price at checkout; receipts itemize rate, platform fee and card processing; ledger | `bookings/pricing.py`, `bookings/payments.py`, `PaymentTransaction` |
| F-08 Search by ZIP/city/location with all filters and sorts; "New" coaches not ranked last | `coaches/search.py` |
| F-09 Reviews (completed sessions, once, 14 days), coach replies, owner hide/restore | `bookings/services.py`, `owner/` |
| F-10 Owner area: every list searchable, filterable, CSV export; notes; activity; audit log | `owner/` |
| F-12 / F-13 / F-14 / F-21 Screening: 18+, Stripe Identity, Checkr or Sterling with the FCRA flow (disclosure, consent, Summary of Rights, pre-adverse, adverse), roster check, references, abuse-prevention training, code of conduct; yearly re-check; profile hidden until complete | `compliance/`, **Athlete > Screening**, **Owner > Screening and clearance** |
| F-14 Waivers per player and version (time and IP); medical notes visible to the coach only around a session | `accounts/`, `bookings/` |
| F-15 Cancellation table, weather, satisfaction credit, reschedule proposals | `bookings/services.py` |
| F-16 / F-32 Messaging: contact details masked until a confirmed booking; Venmo/Cash App/Zelle/PayPal, phone numbers and off-platform payment always flagged; owner queue to clear, warn or remove the account | `messaging/`, **Owner > Flagged messages** |
| F-17 Email and SMS notifications (SMS opt-in, STOP) | `core/notify.py` |
| F-18 Complete / no-show, auto-complete after 48h, 48h issue window; refunds come back from the player's Stripe account (see the proposal below) | `bookings/jobs.py`, `bookings/services.py` |
| F-19 (Dec 6) Packs priced from the formula (small pack and the fixed-price top package); the full pack price is charged on the player's account; unused sessions refunded from it | `coaches/models.py` (`sync_packs`), `bookings/` |
| F-20 Mobile from 360px, 44px tap targets | `static/css/site.css` |
| F-21 No under-13 or child logins, birth year only, encrypted medical notes, export and delete | `accounts/`, `core/crypto.py` |
| F-22 Weekly and monthly analytics; Plausible on public pages only | `owner/analytics.py` |
| F-23 Legal pages with versioned acceptance; a new version forces re-acceptance; "Payments on the platform" clauses in the coach, mentor and family terms | `core/`, `messaging/migrations/0004_*` |
| F-31 NIL: running total per family and player, flag at $600 (or one package at $600+), NIL Go report due in 5 business days, school disclosure document, per-player CSV | `compliance/`, **Athlete > NIL**, **Owner > NIL reports** |
| F-24 Report a concern, report queue, one-click coach suspension, FAQ | `core/`, `owner/` |

### Mentorship

| Feature | Where |
|---|---|
| Landing page, mentor search with filters (division, school, position, category, price, rating, availability, time zone) | `/mentorship/`, `/mentorship/mentors/`, `mentorship/views.py` |
| F-29 (Dec 6) 45-minute calls, a free 20-minute intro call, plans of 4 calls ($199) and 8 calls ($349), optional written film reviews; parents can see every call; mentorship counts toward NIL | `mentorship/models.py`, `mentorship/pricing.py`, family plans at `/mentorship/plans/` |
| Mentor application (pending, approved, rejected, suspended), playing-history and background check verification | `/mentorship/apply/`, **Owner > Mentors** |
| Booking with time zones, minimum notice, buffers, blocked dates; no double booking, even for a coach who is also a mentor | `mentorship/slots.py`, `mentorship/services.py` |
| 40% platform fee taken as the application fee, worked out on the server and stored on each booking | `mentorship/pricing.py`, **Owner > Settings** |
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
| **Stripe payments (direct charges)** | `SimulatedGateway` behaves like Stripe test mode and records charges on each player's simulated connected account with an application fee. `StripeGateway` in `bookings/payments.py` is an outline only. | Finish `StripeGateway` with direct charges (`stripe_account=` + `application_fee_amount`), Standard account onboarding links, refunds with `refund_application_fee`, and webhooks; switch the card form to Stripe Payment Element so card numbers never reach the server. Confirm Connect pricing for Standard accounts. |
| **Google sign-in** (F-01) | Not built. | Needs a Google OAuth client; `django-allauth` is the usual route. |
| **Google Calendar** (F-05) | OAuth, free/busy read and event write are written in `coaches/gcal.py` but untested against Google. | Set `GOOGLE_CLIENT_ID`/`SECRET`, add the redirect URI `https://<site>/coach/calendar/callback/`, and test with a real account. |
| **Text messages** | Recorded in the outbox; sent through Twilio only if Twilio settings are present (untested). | Twilio account, A2P 10DLC registration, and an inbound webhook for STOP. |
| **Email** | Console in development. | Any SMTP provider (settings in `.env.example`). |
| **Identity and background checks** | Simulated: Stripe Identity verifies instantly and the owner records the background result (standing in for the provider's webhook). Adapters in `compliance/providers.py` are outlines. | Set `IDENTITY_BACKEND=stripe` (uses the Stripe keys); for checks set `BACKGROUND_BACKEND=checkr` with `CHECKR_API_KEY` and `CHECKR_PACKAGE`, or `sterling` with `STERLING_CLIENT_ID` and `STERLING_CLIENT_SECRET`; add each provider's webhook. |
| **Legal texts** | Placeholders marked for lawyer review, including the payments-on-platform clauses, buyout fee and FCRA documents. | Replace in **Owner > Site content**; saving as a new version asks everyone to accept again. |
| **Founders** | Two placeholder cards on Our Story. | Add each founder's real name, title, photo, biography, soccer background, education and links in **Owner > Our Story and pages > Founders**, then delete or unpublish the placeholders. Hero copy is in **Owner > Site content**. |
| **Player Stripe accounts** | Simulated: "Connect Stripe" on the Screening page creates a fake Standard account. | A Stripe platform account with Connect enabled; Standard onboarding via account links. |
| **Stripe webhook** | `/mentorship/webhooks/stripe/` is built and returns 503 until configured. It confirms or fails payments by booking reference and is safe against Stripe's retries. | Set `STRIPE_WEBHOOK_SECRET`, `pip install stripe`, and add the endpoint in the Stripe dashboard for `payment_intent.succeeded` and `payment_intent.payment_failed`. |
| **Video meetings** | `MEETING_PROVIDER=mentor_link` (default): each mentor saves their own private Zoom/Meet/Teams room link in their calendar settings. | For a separate Zoom meeting per booking, set `MEETING_PROVIDER=zoom` and `ZOOM_ACCOUNT_ID`, `ZOOM_CLIENT_ID`, `ZOOM_CLIENT_SECRET` from a Zoom Server-to-Server OAuth app (scope `meeting:write:admin`). |
| **Mentor Agreement** | Placeholder text marked for lawyer review. | Replace in **Owner > Site content > Legal**. |
| **Footage storage** | Uploads go to `PRIVATE_MEDIA_ROOT` on the server disk (250 MB limit, changeable by the owner). | Keep a persistent disk, or move private files to S3-style storage with signed links for large volumes. |

Defaults (all changeable in **Owner > Settings**, which shows worked examples of every price): instant book on, free cancellation up to 24 hours, service area of DC, nearby Maryland and Northern Virginia ZIP prefixes (200–212, 214, 217, 220–223). The Dec 6 pricing defaults are below.

## Dec 6 engineering summary: what changed

The Dec 6 summary is treated as the source of truth until the PRD is updated. The old F-07 flow (platform charges, then transfers) is no longer used for new payments.

**Training prices (formula).** The family pays one all-in price: the player's rate divided by 80%, rounded up to a whole dollar ($80 rate → $100). The platform fee is the difference; Stripe processing (2.9% + 30¢) is grossed up and comes out of the platform's share, never the player's rate ($80 rate: player $80, platform fee $16.80, processing $3.20). Packs: the player is paid 75% of their rate per pack session; the small pack is 5 sessions at the single price less 12%, rounded to a price ending in 9 ($80 rate: $439, player share $300); the top package is a fixed $599 with the session count set by each player's rate.

**Mentorship (F-29).** 45-minute calls, 40% platform fee. Plans: $199 for 4 calls and $349 for 8 calls (the player gets $113.33 and $198.98 after the fee and processing). A free 20-minute intro call. Calls show to the parent account. Mentorship income counts toward NIL.

**Clearance and anonymity (F-04, F-13, F-30).** The owner keeps a clearance record per player (playing status, school, conference, the school's written confirmation, cleared for named profile / training / mentorship). Former players and school-cleared current players get a named profile; everyone else gets an anonymous credential-only profile (e.g. "Current D1 defender, Big East"). Logged-in parents see the full identity once they book.

**Screening (F-12/13/14/21).** Each player works through **My account > Screening**: 18+ confirmation, photo ID (Stripe Identity), background check with the FCRA steps in order (standalone disclosure, consent signed with their name, Summary of Rights), roster and soccer-history check, references, abuse-prevention training certificate (PDF/JPG/PNG, 10 MB), and the code of conduct. The owner records results, sends pre-adverse and (after the waiting period) final adverse action notices. Everything is re-checked every 365 days; a re-check in progress keeps a clear result valid. Profiles stay hidden until every step is done.

**NIL (F-31).** Running totals per family–player pair, net of refunds. At $600, or on any single package of $600 or more, a flag is raised and the player is told a NIL Go report is due within 5 business days. Players can mark it reported, print a school disclosure document and download a CSV; the owner has the same per player plus **Owner > NIL reports**.

**Off-platform protection (F-16, F-23, F-32).** Contact details are masked until a confirmed booking. Payment apps, phone numbers and off-platform payment talk are flagged before and after booking; the sender is warned and owners are notified. **Owner > Flagged messages** lets you mark a flag fine, warn the sender, or remove the account (suspends it, hides and cancels their profile with full refunds, and tells them why). The coach, mentor and family terms gained matching "Payments on the platform" clauses with placeholders for counsel.

### F-18 proposal: refunds and holds with direct charges

With direct charges the money settles in the player's own Stripe account, so the platform can't hold a payout the way it could with transfers. Proposal, as built:

1. **No payout hold.** Stripe pays the player on their normal schedule. The 48-hour issue window still exists: a reported issue pauses the completion and goes to the owner.
2. **Refunds come from the player's account.** A refund is created on the connected account (`refund` with `refund_application_fee`), so the player's balance funds the player's share and the platform returns its proportional share of the fee. Pack and plan refunds are per unused session/call.
3. **Processing.** Stripe does not return processing fees on refunds; that cost stays with the platform for training (it was in the platform's cut) and follows the mentorship processing setting for mentorship.
4. **Risk to confirm.** On Standard accounts, if a player's balance can't cover a refund, Stripe may debit their bank account, and the platform may be liable for the shortfall depending on the Connect setup. Confirm with Stripe before launch; the fallback is to refund from the platform balance and recover it from the player's next payment.

### Open questions (built as settings or placeholders)

| Question | Where it lives now |
|---|---|
| Is the intro call paid, and how much? | **Owner > Settings > Platform pays the player per intro call** (default $0, unpaid) |
| Who pays for background checks? | **Owner > Settings > Who pays for background checks** (platform by default; if the player pays, the fee is charged and recorded in the ledger) |
| Mentorship processing: from the player's 60% or from the platform fee? | **Owner > Settings > Mentorship card processing comes** (default from the player's share, matching the Dec 6 per-call figures) |
| Sharetribe | On hold; nothing depends on it. |
| School confirmations for named current players | Uploaded per player in **Owner > Screening and clearance**; required before a current player can be named. |
| For the lawyer | Buyout fee amount (`[AMOUNT TO BE SET BY COUNSEL]`), whether to include a non-solicit clause (placeholder, off by default), the FCRA disclosure, consent and adverse action texts, and the adverse-action waiting period (default 5 business days). |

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
