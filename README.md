# CoursePilot AI

CoursePilot is a local, Windows-friendly course study assistant. It provides a web dashboard, a persistent Playwright Chromium session, course discovery, lesson notes, exercise drafts, and evidence-based progress tracking.

CoursePilot is designed to help you understand course material. It does not bypass sign-in, fake video attendance, submit graded work, or mark a course complete without user-provided evidence.

## What it can do

- Open course pages in a persistent Chromium profile so you can sign in manually.
- Inspect the current page and discover same-origin course links.
- Store courses, lessons, notes, exercises, jobs, and progress in SQLite.
- Extract visible text and captions, then create structured notes.
- Find practice and assessment prompts and prepare drafts for review.
- Run a guided agent with pause, resume, stop, and approval checkpoints.
- Track completion separately from reading or processing lesson content.
- Provide a controlled local demo course and fixture video.

The current UI walks through four steps: add a course link, open the browser and sign in, discover lessons, then study with notes and the guided agent.

## Requirements

- Windows 10 or 11
- Python 3.12
- Chromium installed through Playwright
- Node.js is optional; there is no separate frontend build or npm server

## Install and run

Open PowerShell and run:

```powershell
Set-Location 'D:\TESting\testing\cousrse complete bot'
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m playwright install chromium
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
python -m coursepilot
```

If PowerShell blocks virtual environment activation, either allow scripts for the current user or run the executable directly:

```powershell
.\.venv\Scripts\python.exe -m coursepilot
```

After dependencies are installed, you can start the app with:

```powershell
.\scripts\start-coursepilot.ps1
```

The application UI and API are served by the same backend process. The default address is `http://127.0.0.1:8000`; host and port are configurable in `.env`. Keep the server terminal open while using the app. Press **Ctrl+C** there to stop it.

## Local URLs

| Purpose | URL |
| --- | --- |
| CoursePilot dashboard | http://127.0.0.1:8000/ |
| API documentation | http://127.0.0.1:8000/docs |
| Health check | http://127.0.0.1:8000/api/health |
| Demo course | http://127.0.0.1:8000/demo |
| Demo login fixture | http://127.0.0.1:8000/demo/login |

Use the configured host and port if you change them in `.env`.

## First course workflow

1. Start CoursePilot and open the dashboard.
2. Paste a course URL and choose **Continue in browser**.
3. Sign in manually in the Chromium window if the course requires an account. Return to the dashboard and confirm sign-in.
4. Choose **Discover lessons** to save the course outline.
5. Select a discovered lesson and choose **Make lesson notes** to create study notes.
6. Choose **Start guided agent** to process discovered pages. The agent can pause at approval checkpoints; you can pause, resume, or stop it.
7. Use **View course report** to review saved structure, notes, and progress evidence.

For a local end-to-end fixture, use `http://127.0.0.1:8000/demo`. The demo login accepts any name and is only a local fixture. `/demo/broken` is available for error-recovery checks.

CoursePilot uses its own Chromium profile under `playwright-profile/`. It does not share Brave’s cookies or existing login. Sign in manually in the CoursePilot browser when using a private course.

## AI provider setup

The default `COURSEPILOT_AI_PROVIDER=mock` is a deterministic test provider. It requires no API key and supports demo notes and practice examples; it is not a live AI model.

For live note generation and exercise drafts, configure an OpenAI-compatible provider in `.env`:

```dotenv
COURSEPILOT_AI_PROVIDER=openai_compatible
COURSEPILOT_AI_API_KEY=your-own-key
COURSEPILOT_AI_BASE_URL=https://api.openai.com/v1
COURSEPILOT_AI_MODEL=gpt-4o-mini
COURSEPILOT_AI_TIMEOUT_SECONDS=30
```

Use your own key. Do not commit `.env` or paste keys into source files. The example file contains no real key, and settings endpoints do not return the key.

## Configuration

`.env.example` documents the supported local settings, including:

| Setting | Default | Purpose |
| --- | --- | --- |
| `COURSEPILOT_HOST` | `127.0.0.1` | Local server bind address |
| `COURSEPILOT_PORT` | `8000` | Local server port |
| `COURSEPILOT_DATA_DIR` | `./data` | SQLite database location |
| `COURSEPILOT_PROFILE_DIR` | `./playwright-profile` | Persistent Chromium profile |
| `COURSEPILOT_ALLOW_LOCAL_FIXTURES` | `1` | Allows the built-in local demo fixtures |
| `COURSEPILOT_AI_PROVIDER` | `mock` | AI provider selection |

Keep the server bound to loopback unless you understand the security implications of exposing it to a network.

## Verification

Run the project checks from PowerShell:

```powershell
Set-Location 'D:\TESting\testing\cousrse complete bot'
.\.venv\Scripts\python.exe -m compileall -q coursepilot tests
.\.venv\Scripts\python.exe -m pytest -q
```

Browser integration tests need Playwright Chromium and a desktop-capable environment. The application has no standalone frontend build step; its dashboard is served by FastAPI.

## Project structure

```text
coursepilot/
  api.py             FastAPI routes, dashboard, and local demo pages
  browser.py         Persistent Playwright browser and page inspection
  exercises.py       Exercise classification and draft workflow
  orchestration.py   Guided jobs and pause/resume/approval checkpoints
  providers.py       Mock and OpenAI-compatible AI providers
  sandbox.py         Restricted Python and read-only SQL helpers
  store.py           SQLite persistence and migrations
  assets/            Local demo video fixture
scripts/
  start-coursepilot.ps1
tests/               Unit, browser, learning, and HTTP smoke tests
data/                Local database and runtime logs (not committed)
playwright-profile/  Persistent browser state (not committed)
```

## API overview

- Browser: `/api/browser/start`, `/api/browser/status`, `/api/browser/login-confirmed`, `/api/browser/inspect`, `/api/browser/navigate`, `/api/browser/scroll`, `/api/browser/screenshot`, `/api/browser/video/playback`, `/api/browser/stop`
- Courses and discovery: `/api/courses`, `/api/discover`, `/api/courses/{id}`, `/api/courses/{id}/report`, `/api/courses/{id}/knowledge`
- Lessons: `/api/lessons/{id}/video`, `/api/lessons/{id}/process`, `/api/lessons/{id}/notes`
- Exercises and approvals: `/api/lessons/{id}/exercises/draft`, `/api/exercises/{id}/approval`
- Guided jobs: `/api/courses/{id}/jobs`, `/api/jobs/{id}`, `/api/jobs/{id}/pause`, `/api/jobs/{id}/resume`, `/api/jobs/{id}/stop`
- Settings and health: `/api/settings`, `/api/providers/test`, `/api/health`

## Data and limitations

SQLite data is stored under `data/` by default. Schema updates are additive and preserve existing records. Chromium state is stored under `playwright-profile/`.

The browser limits navigation to the course origin and blocks private-network targets except for the configured local demo. Platform support is generic page and link inspection; course sites can use structures that discovery cannot interpret. Login, CAPTCHA, MFA, proctoring, payment, restricted content, and graded work require the learner’s direct participation.

Video support reads player metadata, caption tracks, and visible transcripts. Audio-only transcription, OCR, and FFmpeg processing are not included. Search uses keyword retrieval; semantic/vector search is not included. The Python helper uses an AST allowlist and timeout but is not an OS-level sandbox for hostile code.
