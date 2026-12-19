# Lecturer Request Assistant

A lightweight lecturer request workspace built with FastAPI, plain HTML/CSS/JavaScript, Groq and Neon PostgreSQL.

It supports:

- Leave and substitution requests
- AV/classroom support requests
- Extra tutorial-hour requests
- A form workflow and a natural-language AI chat workflow
- Request drafts, chats, status tracking and HOD approval/notification states

The ERP remains optional for this MVP. Without `ERP_BASE_URL`, submissions use a clearly identified mock adapter.

## Current MVP behavior

- A chat represents one request/application. More than one chat message is not a new application.
- Lecturers can start a request from the AI chat or from the form.
- Backend validation and availability checks remain authoritative.
- Groq assists with request clarification and natural-language responses; it does not independently approve or submit requests.
- A HOD-assigned leave request can remain `pending_hod` until an approval status update.
- Application success should be expressed as submission to HOD, not as immediate assignment or approval.

## Technology

- Python/FastAPI
- Pydantic
- Neon PostgreSQL
- Groq API
- Plain HTML/CSS/JavaScript
- pytest
- Optional Playwright browser smoke tests

No Node.js build step is required.

## Prerequisites

- Windows PowerShell
- Python 3.11 or newer
- A Neon PostgreSQL database
- A Groq API key for live AI replies

Check Python:

```powershell
python --version
```

## Quick start

Open PowerShell in the project directory:

```powershell
cd D:\project
python -m pip install -r requirements.txt
```

Create local configuration:

```powershell
Copy-Item .env.example .env
```

Do not overwrite an existing `.env` if it already contains configuration:

```powershell
Test-Path .env
```

Fill [`.env`](.env) locally, then start FastAPI:

```powershell
python -m uvicorn app:app --host 127.0.0.1 --port 8010
```

Open:

- Form: http://127.0.0.1:8010/
- AI chat: http://127.0.0.1:8010/static/chat.html
- API documentation: http://127.0.0.1:8010/docs
- Health: http://127.0.0.1:8010/health

Stop the server with `Ctrl+C`.

Port 8010 is the documented local MVP port. If Windows reports that a port is unavailable, choose another free port and update the browser URL:

```powershell
python -m uvicorn app:app --host 127.0.0.1 --port 8011
```

## Environment variables

Never commit `.env`, API keys or database passwords.

| Variable | Required | Use |
|---|---:|---|
| `DATABASE_URL` | Yes for persistent MVP data | Neon pooled application connection |
| `DATABASE_URL_UNPOOLED` | Schema/migration use | Neon direct/unpooled connection |
| `GROQ_API_KEY` | Yes for live AI replies | Server-side Groq credential |
| `GROQ_MODEL` | Recommended | Groq model ID |
| `ERP_BASE_URL` | No | Real ERP base URL |
| `ERP_API_KEY` | Only for configured real ERP | ERP credential sent server-side |
| `MOCK_LECTURER_ID` | Optional | Demo lecturer identifier |
| `INSTITUTION_TIMEZONE` | Optional | Institution timezone |

Example template:

```dotenv
DATABASE_URL=
DATABASE_URL_UNPOOLED=
GROQ_API_KEY=
GROQ_MODEL=openai/gpt-oss-20b
ERP_BASE_URL=
ERP_API_KEY=
MOCK_LECTURER_ID=L001
INSTITUTION_TIMEZONE=Asia/Kolkata
```

Use the pooled Neon URL for normal FastAPI traffic. Use the direct/unpooled URL for migrations or direct database administration.

## Neon setup

1. Create a Neon project/database.
2. Copy the pooled and direct connection strings.
3. Set `DATABASE_URL` and `DATABASE_URL_UNPOOLED` in local `.env`.
4. Apply [schema.sql](schema.sql) if migrations/startup do not apply it.

The app reports whether Neon was reached through `/health`.

If `DATABASE_URL` is absent or Neon cannot be reached, the app may use an explicitly labelled in-memory fallback. Memory fallback is not persistent and should not be used to demonstrate database storage.

## Groq setup

Set `GROQ_API_KEY` locally. `GROQ_MODEL` can default to `openai/gpt-oss-20b`, but model availability and account support can change.

Groq is used for natural-language clarification and request chat replies. The backend owns:

- required-field checks
- schema and date/time validation
- substitute/timetable/availability checks
- request payload construction
- approval/status transitions

The chat must not claim substitute availability or approval unless the backend/database verifies it.

If Groq is unavailable or the key is missing, `/health` should be used to confirm integration state. The app should not present deterministic mock text as a live AI answer.

## ERP variables

`ERP_BASE_URL` and `ERP_API_KEY` are optional.

- `ERP_BASE_URL`: the real ERP API origin, for example `https://erp.example.edu`.
- `ERP_API_KEY`: a server-side ERP credential.

If `ERP_BASE_URL` is blank, the MVP uses a mock ERP adapter and should return/mock mode explicitly.

The ERP URL and authentication format must match the institution's actual ERP contract. Do not guess or expose ERP credentials.

## Main routes

- `GET /health`
- `POST /api/v1/drafts/analyze`
- `GET/PATCH/DELETE /api/v1/drafts/{draft_id}`
- `POST /api/v1/drafts/{draft_id}/chat`
- `POST /api/v1/drafts/{draft_id}/availability`
- `POST /api/v1/drafts/{draft_id}/submit`
- `GET/POST /api/v1/chat/sessions`
- `GET /api/v1/chat/sessions/{session_id}`
- `POST /api/v1/chat/sessions/{session_id}/messages`
- `GET /api/v1/requests`
- `PATCH /api/v1/requests/{request_id}/status`
- `GET /api/v1/notifications`
- `POST /api/v1/erp/lecturer/leave-substitution`

Chat behavior:

- Opening a new request chat creates a new application.
- Additional messages in that chat update the same request/application.
- Deleting/cancelling an application is an application action, not an assumption that every message creates a new chat.

## Tests

Run backend tests:

```powershell
cd D:\project
python -m pytest -q
```

Optional browser smoke test setup:

```powershell
python -m pip install playwright
python -m playwright install chromium
```

## Security

- `.env` is ignored by Git.
- Never commit Neon or Groq credentials.
- Never place credentials in `static/` or browser JavaScript.
- Redact secrets from logs and screenshots.
- Rotate credentials that have already been exposed.
- The mock lecturer identity is not production authentication.

## Repository

GitHub: https://github.com/Davanahs/lecturer
