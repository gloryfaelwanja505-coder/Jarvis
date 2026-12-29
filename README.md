# JARVIS

JARVIS is a local-first personal assistant with a FastAPI backend, a React
command-center UI, persistent SQLite data, and an opt-in scheduled calling
control plane. Calls default to disabled. Internet audio, online AI providers,
and chargeable telephone calls are reported as unavailable until their
dependencies and explicit permissions are configured.

The initial release is intended for one trusted user. Private API routes require
a password-authenticated, HttpOnly session. Local Ollama is the default; cloud
providers and cloud fallback are disabled unless explicitly enabled in the
backend configuration.

## What works

- Local Ollama chat with persistent conversation history by default. Ollama
  responses stream into the UI and chat data stays on-device when Ollama runs
  locally. OpenAI Responses API and Gemini are available through the shared AI
  provider router when explicitly selected and configured.
- The selected provider and per-provider models persist in the existing
  assistant profile. Chat, streaming, and call conversations use the same
  provider routing, timeout, error, and local-only rules.
- Persistent chat-task status and checkpoints, safe interruption recovery, and
  user-confirmed retries. A completed request ID returns its saved response;
  unfinished work is never replayed automatically.
- User-approved preferences and configurable assistant personality persist
  locally and can inform future conversations.
- Local email/message drafts can be reviewed and approved, with status and
  audit history. Approval does not send; delivery providers are not configured.
- Editable daily morning and evening schedules (defaults: 07:00 and 17:00
  Africa/Nairobi time), Do Not Disturb, retry controls, and call history.
- Persistent call sessions and attempt outcomes, unique daily occurrence keys,
  active-call overlap protection, and recovery of missed/interrupted calls
  after a backend restart.
- Token-protected schedule/history APIs and WebSocket signaling; optional
  HTTPS/WSS enforcement.
- Optional Ollama, OpenAI, Gemini, DeepSeek, and Groq voice-conversation
  backends. Ollama is the default and can operate locally when a matching model
  is installed.
- Optional WebRTC audio with authenticated SDP/ICE signaling, microphone and
  speaker controls, browser reconnection, and local Whisper/Piper adapters.
- Optional Twilio outbound telephone calls and signed status/media webhooks.
  Test mode is on by default and blocks paid calls.

The UI reports the current runtime capabilities. No live WebRTC audio or
telephone call has been verified in this environment. A browser cannot receive
calls while closed, and no Android push-notification companion is included.
Keep the dashboard connected for internet calls; a backend scheduler alone
cannot wake a powered-off laptop or closed browser.

## Requirements and local setup

- Ubuntu or another Linux distribution
- Python 3.12+
- Node.js 20+ and npm
- Ollama with the configured model for local chat (default:
  `llama3.2:1b`). No cloud API key is required for this setup.

```bash
cp backend/.env.example backend/.env
chmod 600 backend/.env
```

Set `JARVIS_AUTH_PASSWORD` in `backend/.env` to a unique password of at least
12 characters before starting. Never use an example password or commit
`backend/.env`.

Generate a private calling token:

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

Put that value in `JARVIS_CALLING_ACCESS_TOKEN` in `backend/.env`; do not
commit the file. Install and start the local app:

```bash
./scripts/install.sh
./scripts/start.sh
```

Open <http://127.0.0.1:5173>. The API listens on
<http://127.0.0.1:8000>; health is at `/api/health`. The scripts run in the
foreground; use Ctrl+C to stop them. The backend and frontend development
servers bind to localhost by default. Calling settings and call history also
require the configured calling access token in the calling dashboard.

For manual setup, create a Python virtual environment, install
`backend/requirements.txt`, run `uvicorn app.main:app` from `backend/`, and run
`npm install && npm run dev` from `frontend/`.

The FastAPI lifespan applies the Alembic calling migration and seeds the
07:00/17:00 schedules. Call scheduling is globally disabled by default; enable
it in the dashboard. Schedule times are interpreted in the selected IANA
timezone and saved in SQLite.

## Optional local voice stack

Install the extra Python packages only when enabling offline voice:

```bash
.venv/bin/python -m pip install -r backend/requirements-voice.txt
```

Download a compatible Vosk model yourself and set `JARVIS_VOSK_MODEL_PATH`;
models are not downloaded automatically. Background listening is opt-in from
JARVIS Settings and requires browser microphone permission, a local speech
recognizer, and a compatible openWakeWord model configured with
`JARVIS_WAKE_WORD_MODEL_PATH`. Audio is streamed to the local backend for wake
word detection; after detection, the utterance is transcribed locally. The
default requested phrase is `Hello JARVIS Scott here`
(`JARVIS_WAKE_WORD_PHRASE`). This setting labels the phrase; it does not adapt
or train a wake-word model, so the configured model must recognize that phrase.
When the local model or recognizer is missing, background listening stays
unavailable and the UI reports that state. Whisper remains an optional
alternative and may download its model on first use.

Install Piper and a compatible voice model separately, then set
`JARVIS_PIPER_BINARY` and `JARVIS_PIPER_MODEL_PATH`. Use
`JARVIS_PIPER_LENGTH_SCALE` to adjust speaking speed. Voice model downloads are
manual; nothing is fetched automatically. Browser microphone access requires
a secure context (localhost is allowed by browsers). Configure a TURN server
for networks where direct ICE/STUN connectivity is insufficient; TURN
credentials are returned only to an authenticated calling dashboard.

These are optional audio dependencies. The automated test suite does not
download speech models or claim live audio quality. If the optional packages,
local model files, or Piper binary are missing, JARVIS still starts and reports
voice features unavailable.

## AI provider configuration

`LOCAL_ONLY=true`, `DEFAULT_AI_PROVIDER=ollama`, and
`ALLOW_CLOUD_FALLBACK=false` are the safe defaults. In local-only mode JARVIS
rejects cloud provider selection and does not probe cloud providers from its
status endpoint. Ollama must be running with the configured model. An
unavailable local model results in a visible failure; prompts are not sent to
a cloud provider.

To opt into cloud AI, set `LOCAL_ONLY=false`, explicitly choose a provider, and
configure its credentials. Cloud fallback remains disabled unless explicitly
enabled with `ALLOW_CLOUD_FALLBACK=true`. Cloud provider requests send the
conversation context to that provider.

| Provider | Required settings | Data handling |
| --- | --- | --- |
| `ollama` (default) | Running Ollama and a matching `JARVIS_OLLAMA_MODEL` | On-device when Ollama runs locally |
| `openai` | `OPENAI_API_KEY`, optional `OPENAI_MODEL` | Conversation context is sent to OpenAI |
| `gemini` | `JARVIS_GEMINI_API_KEY`, optional `JARVIS_GEMINI_MODEL` | Transcript text is sent to Google |
| `claude` | `ANTHROPIC_API_KEY`, optional `CLAUDE_MODEL` | Conversation context is sent to Anthropic |
| `deepseek` | `DEEPSEEK_API_KEY`, optional `DEEPSEEK_MODEL` | Transcript text is sent to DeepSeek |
| `groq` | `JARVIS_GROQ_API_KEY`, optional `JARVIS_GROQ_MODEL` | Transcript text is sent to Groq |

The authenticated dashboard can persist provider and model selections. Provider
status verifies access to the configured model through the provider's model
catalog; it does not send a generation request. "Connected" is shown only when
that check succeeds. Local-only mode rejects cloud selection, skips cloud
status probes, and never falls back to a cloud provider.

Speech recognition runs locally. Audio is processed in memory and is not
recorded. The transcribed text is sent to the selected AI provider to generate
responses; transcript retention in SQLite is off by default and can be enabled
in the dashboard. Stored transcripts redact common credential formats.

## Optional telephone calling

The provider defaults to `none`, and `JARVIS_TEST_MODE=true` blocks outbound
calls even when credentials exist. Live Twilio calls require all of the
following:

1. A Twilio account with billing enabled and a configured caller ID.
2. `JARVIS_TELEPHONE_PROVIDER=twilio`, account SID, auth token, from/to numbers,
   and a public HTTPS base URL in `backend/.env`.
3. HTTPS status callbacks and a reachable WSS media-stream endpoint.
4. The local Whisper/Piper voice stack and a working AI provider.
5. `JARVIS_TEST_MODE=false`, then explicit billing consent and telephone
   fallback enablement in the dashboard.

Telephone calls can incur charges. Never disable test mode or enable fallback
unless the account, destination number, and billing implications are understood.
Credentials stay in the backend environment and are never returned to React.
`test_mode` is intentionally enabled by default; no real phone call is made by
the automated tests.

## Production and availability

- Build and serve the frontend from FastAPI (not Vite's development server):

  ```bash
  npm --prefix frontend ci
  npm --prefix frontend run build
  ./scripts/start-production.sh
  ```

  `start-production.sh` serves the built app and API from one origin, uses one
  Uvicorn worker (required for the in-process scheduler/session state), and
  binds to localhost unless explicitly configured otherwise. Docker is not
  required. Keep the environment file mode `0600`.
- Terminate TLS at a trusted reverse proxy and set `JARVIS_REQUIRE_HTTPS=true`.
  Set `JARVIS_FORWARDED_ALLOW_IPS` to the exact proxy IP(s) and configure
  `JARVIS_CORS_ORIGINS` to the exact public dashboard origin. The production
  script trusts only `127.0.0.1` for forwarded headers by default; do not set
  the value to `*` on a reachable interface.
- `GET /api/health` reports process/scheduler health and the verified selected
  provider status; provider checks are bounded to five seconds.
  `GET /api/ready` returns 200 after migrations and scheduler startup and 503
  otherwise.
- Use a single Uvicorn worker for the in-process scheduler and call signaling.
  The SQLite database is appropriate for a single-host deployment; configure a
  PostgreSQL SQLAlchemy URL and install a PostgreSQL driver for a larger
  deployment.
- The frontend and backend must be served from the same origin. Do not expose
  the development Vite server publicly.
- Back up SQLite while the app is stopped, or use SQLite's online backup API.
  For a quick offline copy, stop JARVIS and copy `data/jarvis.db` to protected
  backup storage. Test restoration on a separate copy before relying on it.
- The single-user session expires after eight hours. Sessions are held in
  process memory and are invalidated on logout or server restart. Login is
  limited to five failed attempts per client IP in a 15-minute window.
- AI usage counts are process-local. Pricing may be unknown, and the optional
  monthly-spending setting is not enforced; do not rely on it as a billing cap.
- Keep the backend on an always-on host for reliable scheduling. When it starts
  after a scheduled time, it records the missed occurrence instead of silently
  placing a late call. Calls interrupted by a backend restart are marked failed.
- Chat requests interrupted by cancellation, restart, or graceful shutdown are
  marked interrupted in the conversation history. JARVIS does not automatically
  repeat them; the user can request one bounded retry. Provider requests use
  `AI_REQUEST_TIMEOUT` (default 60 seconds); the chat task has a 90-second
  upper bound. Chat currently has no tools for sending messages, emails, or
  initiating calls.
- Do not put AI or telephony credentials in frontend files, browser storage, or
  source control. Protect the SQLite database and `.env` file.

There is no Android companion or push notification service yet. Do not rely on
a browser tab for background delivery while the device is asleep or the app is
closed.

## API

- `GET /api/health` — process and scheduler status.
- `GET /api/ready` — startup and migration readiness.
- `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/session` —
  single-user session endpoints. Private APIs require the HttpOnly session
  cookie; writes also require same-origin request verification.
- `GET /api/ai/status`, `GET /api/ai/providers`, `POST
  /api/ai/providers/{provider}/test`, `PUT /api/ai/provider`, and `PUT
  /api/ai/model` — provider status and persisted provider/model selection.
- `GET|POST /api/memory`, `DELETE /api/memory/{id}` — explicitly approved
  preferences stored locally and included as conversation context.
- `GET /api/voice/status`, `POST /api/voice/transcribe`,
  `WS /api/voice/wake-word`, and `POST /api/voice/speak` — optional local voice
  capabilities. Background listening requires explicit opt-in and a configured
  local wake-word detector and speech recognizer.
- `GET /api/actions`, `POST /api/actions/drafts`, and
  `POST /api/actions/{id}/approve` — local email/message drafts and audit trail.
  Approval does not send anything; Gmail/SMS/WhatsApp adapters are unavailable.
- `POST /api/chat` and `POST /api/chat/stream` — local Ollama by default, or
  any explicitly selected and configured provider.
- `GET /api/conversations/{id}` also returns the conversation's latest chat task
  statuses for interruption recovery. Chat requests may provide a UUID
  `task_id` to make retries idempotent.
- `GET /api/calling/status` — available capabilities (no credentials).
- `GET/PUT /api/calling/schedules` — authenticated daily schedule controls.
- `GET/PUT /api/calling/preferences` — authenticated calling permissions.
- `GET /api/calling/sessions` — authenticated call history and attempts.
- `GET /api/calling/webrtc-config` — authenticated ICE/TURN configuration.
- `WS /api/calling/ws` — authenticated call controls and WebRTC signaling.
- `/api/calling/webhooks/twilio/*` — signed provider callbacks.

Calling HTTP requests use `X-Calling-Token`; the WebSocket negotiates
`jarvis.v1` and `jarvis-token.<configured-token>` subprotocols. Keep the token
private and use HTTPS/WSS off localhost.

## Development and tests

```bash
PYTHONPATH=backend .venv/bin/python -m pytest backend/tests -q
cd frontend
npm test
npm run build
```

The tests use temporary SQLite databases and mock the Ollama, OpenAI, and
Gemini network boundaries; they verify provider persistence, model selection,
streaming, timeout/cancellation behavior, and local-only routing as well as
scheduling, authentication, and telephone safeguards. They do not prove live
provider connectivity, model quality, real browser microphone negotiation, or
Twilio billing behavior.

## Project layout

```text
backend/app/             FastAPI, calling, providers, audio, security, database
backend/migrations/      Alembic schema revisions
backend/tests/           Backend API, scheduler, and calling tests
frontend/src/             React assistant and calling dashboard
scripts/                  Local install and combined startup scripts
data/                     Runtime SQLite database (ignored by Git)
```
