<div align="center">

# Memory Soundscape

**See a memory. Hear its atmosphere.**

Turn a photograph and a short story into an editable, layered soundscape you
can save and revisit in a private memory gallery.

</div>

![Memory Soundscape landing page](readme_images/title_page.png)

Memory Soundscape explores a simple idea: photographs preserve what a moment
looked like, but sound can help bring back how it felt. A user provides a photo
and a short description; the application interprets their atmosphere, selects
three or four fitting sounds from a local audio library, and arranges them into
an interactive mix.

The result is a suggestion, not a finished or factual reconstruction. Every
audio layer can be previewed, enabled or disabled, moved on the timeline, and
adjusted in volume before the memory is saved.

## Why it is interesting

- **A different way to revisit memories.** It combines photographs, writing,
  ambient sound, and music in one gallery experience.
- **AI suggestions remain editable.** Users stay in control instead of receiving
  a fixed, unexplained result.
- **Each mix has structure.** Suggested tracks receive roles, start times,
  durations, fades, and balanced volume levels.
- **Personal by design.** Accounts have separate galleries, and memory queries
  and uploaded-photo routes enforce account ownership.
- **Useful without a huge public asset bundle.** A small generated demo library
  makes a fresh copy runnable while larger local audio collections remain
  separate.

## How it works

```text
Photograph + written memory
            ↓
Gemini extracts mood and searchable audio cues
            ↓
The local catalogue ranks matching sounds
            ↓
A validated 3–4 layer mix opens in the editor
            ↓
The user adjusts and saves it to a private gallery
```

1. **Create an account.** Each account begins with an empty private gallery.
2. **Add a memory.** Upload a JPG, PNG, or WebP image and write a short
   description.
3. **Suggest sounds.** Gemini interprets the scene while the server searches
   its local catalogue for suitable audio.
4. **Shape the mix.** Preview layers, switch them on or off, and change their
   volume and start time.
5. **Save and revisit.** The photograph, story, atmosphere, selected tracks,
   and mixer settings stay together as one gallery entry.

## Product tour

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>1. Add a photograph and story</strong><br><br>
      <img src="readme_images/memory_upload.png" alt="Memory upload and description form">
    </td>
    <td width="50%" valign="top">
      <strong>2. Review and edit the suggested mix</strong><br><br>
      <img src="readme_images/sound_mixer.png" alt="Editable mixer with four suggested audio layers">
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>3. Build a private memory gallery</strong><br><br>
      <img src="readme_images/memory_gallery.png" alt="Private gallery with two example memories">
    </td>
    <td width="50%" valign="top">
      <strong>4. Reopen a saved audiovisual memory</strong><br><br>
      <img src="readme_images/memory_post.png" alt="Saved memory with its photograph and soundscape">
    </td>
  </tr>
</table>

The screenshots use example content to demonstrate the complete workflow.

## Try it locally

### Requirements

- Python 3.11 or newer
- A Gemini API key for image-and-text analysis
- A modern browser with Web Audio support

After cloning the repository, run:

```bash
cd memory-soundscape-flask
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env.local
```

Open `.env.local` and provide your Gemini key:

```text
GEMINI_API_KEY=your-key
GEMINI_MODEL=gemini-3.1-flash-lite
```

Start the development server:

```bash
python -m flask --app run run --debug
```

Then visit <http://127.0.0.1:5000>, register an account, and select
**Create a memory**.

If Conda's `(base)` environment intercepts Flask, use the virtual environment
directly:

```bash
.venv/bin/python -m flask --app run run --debug
```

## What is included

- Password reset by email and permanent account deletion
- Account registration, login, logout, password hashing, signed sessions, and
  CSRF protection
- Separate galleries and media access for each account
- Two-stage Gemini scene interpretation and soundscape planning
- Local catalogue search and server-side validation of AI output
- An interactive browser mixer with playback and per-track controls
- SQLite persistence for accounts, memories, and track arrangements
- Private filesystem storage for uploaded photographs
- Four procedurally generated demo sounds and a user-free seed database
- Automated tests, a production WSGI entry point, and a Dockerfile

## Configuration

| Variable | Purpose | Local default |
| --- | --- | --- |
| `GEMINI_API_KEY` | Authenticates image-and-text analysis | Required for analysis |
| `GEMINI_MODEL` | Selects the supported Gemini model | `gemini-3.1-flash-lite` |
| `SECRET_KEY` | Signs login sessions and CSRF state | Generated under `instance/` |
| `SESSION_COOKIE_SECURE` | Sends session cookies only over HTTPS | `false` |
| `DATABASE_PATH` | Selects the private SQLite database | `instance/memory_soundscape.db` |
| `UPLOAD_FOLDER` | Selects private photograph storage | `instance/uploads` |
| `SMTP_HOST`, `MAIL_FROM`, `PUBLIC_BASE_URL` | Switch on password reset emails (see DEPLOYMENT.md) | Off |

For a public HTTPS deployment, provide a long random `SECRET_KEY` through the
host's secret settings and set `SESSION_COOKIE_SECURE=true`.

## Data and privacy

On first start, the clean public seed at `database/seed.db` is copied to a
private runtime database. Accounts, password hashes, memories, session secrets,
and uploaded photographs are stored under `instance/`, which is ignored by Git.

The uploaded photograph and written description are sent to Gemini when a user
requests sound suggestions. The application requests non-persistent API
interactions, but anyone operating a public deployment should still explain
this external processing clearly to users.

Audio and photograph routes require login. Uploaded photographs are returned
only when the signed-in account owns the memory that references them.

## Run the tests

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

The tests use temporary databases and uploads. They do not require a Gemini key
or read local user data. GitHub Actions runs the same suite on pushes and pull
requests.

## Production

Run the included Gunicorn entry point:

```bash
SECRET_KEY=your-production-secret \
SESSION_COOKIE_SECURE=true \
gunicorn --bind 0.0.0.0:8000 wsgi:app
```

The included `Dockerfile` provides the same production entry point. A hosting
service must attach persistent private storage to `instance/`; otherwise user
accounts, memories, and photographs will disappear when the container is
replaced.

SQLite and local uploads are suitable for a small, single-instance deployment.
Scaling across multiple application instances would require a shared database
and private object storage. Hosting systems can check `/healthz` without a user
session.

## Publish online

See [DEPLOYMENT.md](DEPLOYMENT.md) for Vercel. Hosts with a permanent disk can use the
Dockerfile and SQLite.

## Music measurements

`scripts/analyze_music.py` measures the real duration, loudness, and beats of the
local music and stores them in `data/music_analysis.json`. Run it again after
adding music; the instructions are at the top of the script.

## Sound library

`scripts/import_freesound.py` finds, downloads, levels, and adds openly licensed
scene sounds. `scripts/curate_catalog.py` hides unsuitable originals and adds mood
tags and credits. `scripts/describe_music.py` has Gemini listen to the music and
store what it hears. All explain their use at the top. Back up the database first.

## Mixer

- **Swap** on a suggested layer offers other sounds of the same kind. It searches
  the local library and does not use Gemini.
- **👍 and 👎** are stored per account. Liked sounds are suggested more often, and
  disliked ones are no longer suggested to that person.
- Music and background become quieter while an accent plays.
- Textures and accents sit slightly left or right, and all layers share a soft
  room echo. The settings are at the top of the `Mixer` section in
  `app/static/mixer.js`.

## Project layout

<details>
<summary>View the Flask project structure</summary>

```text
memory-soundscape-flask/
├── app/
│   ├── __init__.py          # Application factory
│   ├── config.py            # Paths, environment, and upload limits
│   ├── routes.py            # Accounts, pages, APIs, uploads, and media
│   ├── repository.py        # SQLite reads and writes
│   ├── gemini_service.py    # Gemini scene and mix analysis
│   ├── soundscape.py        # Local search, fallback, and validation
│   ├── static/              # Browser CSS and JavaScript
│   └── templates/           # Jinja HTML templates
├── data/                    # Optional catalogue source data
├── database/seed.db         # Clean schema and four demo catalogue entries
├── public/demo/             # Generated WAV demo library
├── readme_images/           # Product screenshots used above
├── scripts/                 # Rebuild the demo sounds and database seed
├── tests/                   # Account, ownership, and route tests
├── Dockerfile               # Container deployment
├── requirements.txt         # Runtime dependencies
├── run.py                   # Development entry point
└── wsgi.py                  # Production entry point
```

</details>

## Current limitations

- Sound analysis depends on Gemini availability, API quotas, and rate limits.
- The application selects from existing audio; it does not generate original
  music or sound effects.
- A fresh public copy contains only four demo sounds, so its range is limited
  until properly licensed assets are added.
- Suggested sounds are creative interpretations and should not be presented as
  facts about what happened in a memory.
- The included persistence design targets a small, single-instance service.

## Assets, security, and contributions

- Read [ASSETS.md](ASSETS.md) before adding or redistributing photographs,
  music, or sound effects.
- Read [SECURITY.md](SECURITY.md) before deploying or reporting a vulnerability.
- Read [CONTRIBUTING.md](CONTRIBUTING.md) before proposing changes.

Do not commit `.env.local`, `instance/`, runtime databases, user uploads, or
unverified media. The existing ignore rules keep these files outside normal Git
commits.

## License

No software license has been selected for this repository. A person or group
with authority over the project must choose a license before granting others
permission to reuse, modify, or redistribute it.
