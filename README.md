# COMP 3613 Student Accommodation (Phase 2 starter)

Flawed baseline **0.2.0** built on [uwidcit/faststart](https://github.com/uwidcit/faststart) (`96ccfce`).

FastStart provides the SSR shell, JWT cookie auth, SQLModel, `manage.py`, and Render/Docker wiring. The student-accommodation scenario adds domain models/services and a JSON API under `/api` (see `/docs`).

## Quick start

```text
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # Windows: Copy-Item .env.example .env
python manage.py init
python manage.py run
```

Open http://127.0.0.1:5000 — SSR auth shell; scenario JSON under `/api` and OpenAPI at `/docs`.

## Seeded API accounts

| Email | Password | Role |
| --- | --- | --- |
| `admin@example.com` | `admin-dev` | admin |
| `student@example.com` | `stud-dev` | student (registered ID) |
| `incoming@example.com` | `stud-dev` | student (provisional incoming) |
| `landlord@example.com` | `land-dev` | landlord |
| `landlord2@example.com` | `land-dev` | landlord |

JSON login: `POST /api/auth/login` with `{"email","password"}`. Other scenario endpoints identify the caller with the `X-User-Id` header (demo auth).

## In-app messaging

Students can start a private conversation from an active listing they are eligible to browse. The thread stays linked to that listing, and only its student and landlord participants can access it. Landlords can reply only in threads for their own listings. Admins can start private conversations with any one user; admins do not get access to other users' threads.

All authenticated roles can open the **Messages** inbox in the app. JSON endpoints use the same bearer authentication as the other `/api` endpoints:

- `GET /api/conversations` lists the caller's conversations and unread counts.
- `POST /api/conversations` starts or reuses a thread and sends its first message (`body`, plus `listing_id` for a student or `recipient_id` for an admin).
- `GET /api/conversations/{conversation_id}` retrieves a thread and marks received messages as read.
- `POST /api/conversations/{conversation_id}/messages` sends a reply (`body`).
- `DELETE /api/conversations/{conversation_id}` removes a conversation from the caller's inbox.

Chat messages support sent, delivered, and read receipts. A message is marked delivered when the recipient loads their inbox, and read when they open that conversation. The web chat composer supports emoji, voice notes recorded from the browser microphone, images (JPG, PNG, WebP), video (MP4, WebM), PDF, and DOCX attachments up to 10 MB each. Attachments are stored under `app/uploads/messages/` and are served only to conversation participants. This local storage is ignored by Git but is ephemeral on hosts without a persistent disk; configure persistent storage before relying on uploaded attachments in production. Voice recording requires microphone permission and a browser with MediaRecorder support.

Conversation deletion is participant-specific: it hides the conversation and its history only from the person who deleted it. If the other participant sends a later message, a new thread is created for that message. Listing conversations are only reopened for a student while the listing is still available for messaging.

## Browser push notifications

Signed-in users can manage notification categories and browser subscriptions from **Notifications**. Chat messages notify the other participant, listing submissions notify admins, listing review decisions notify landlords, and support requests notify admins. Support requests are available in the admin **Support requests** inbox.

Push delivery uses [OneSignal](https://onesignal.com). Create a OneSignal app (Web Push), then set `ONESIGNAL_APP_ID`, `ONESIGNAL_REST_API_KEY` and `APP_BASE_URL` (the public https URL of the site) in the deployment environment. The REST API key is a secret: never commit it. Use a separate OneSignal app for each environment (localhost is allowed for development). Browsers are linked to users with `OneSignal.login(<user id>)` on every signed-in page, and the server targets users by that external id.

The API exposes `/api/notifications/preferences` and `/api/notifications` for user settings and notification history; browser registration is handled by the OneSignal SDK. Push delivery runs after the main response so push service latency does not block the originating operation.

## Listing review

New listings enter `pending_review` and stay hidden until an admin reviews them.
Admins can approve and publish immediately, request changes, or reject with a
reason from the admin listings page. Requested changes and rejected listings
remain hidden until their landlord updates and resubmits them for review. Review decisions
are stored as append-only records in `review_decision`, including the listing,
admin, decision, reason, and timestamp. Proof-of-ownership PDFs can be attached
to a submission and are available only to admins.

## Student brief

See [`ASSIGNMENT.md`](ASSIGNMENT.md) and [`docs/ACCEPTANCE.md`](docs/ACCEPTANCE.md).

## Tests

```bash
python -m pytest tests -q
```
