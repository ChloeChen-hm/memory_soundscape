# Deploy on Vercel

Locally the app uses SQLite and files in `instance/`. Vercel does not keep local
files, so the online site uses a Supabase PostgreSQL database and Supabase
Storage instead. The two never share data.

## 1. Private keys

Fill in `.env.online` (ignored by Git and Vercel, and never read by the app):

- `DATABASE_URL`: the Supabase **transaction pooler** address with `sslmode=require`
- `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`

## 2. Settings in Vercel

`DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `SECRET_KEY` (long and
random; changing it signs everyone out), and `GEMINI_API_KEY`. Optional:
`GEMINI_MODEL`, `SUPABASE_STORAGE_BUCKET` (default `memory-photos`, must be
private), `TRUSTED_HOSTS`, `ANALYZE_HOURLY_LIMIT`, `ANALYZE_DAILY_SITE_LIMIT`.

### Password reset emails

Resets stay switched off, and the link stays hidden, until `SMTP_HOST`,
`MAIL_FROM` and `PUBLIC_BASE_URL` (such as `https://memory-soundscape.vercel.app`)
are set. Most providers also need `SMTP_USERNAME` and `SMTP_PASSWORD`.
`SMTP_PORT` defaults to 587 and must support STARTTLS. With Gmail, use
`smtp.gmail.com` and an app password.

If a photograph could not be deleted with its account, the next account deletion
retries it. `flask --app run delete-queued-photos` retries it at once.

## 3. Prepare the online data

```bash
python scripts/publish_online.py check
python scripts/publish_online.py sounds
python scripts/publish_online.py database
```

`sounds` uploads the active sounds to a **public** bucket named `sounds`.
`database` first saves a private backup in `instance/backups`, then adds columns
and tables. Accounts and memories are not changed. Photographs are not in the
backup. Repeat both commands after changing the local library.

## 4. Deploy

`vercel.json` runs the app in Mumbai (`bom1`), next to the database. Change it if
the database moves.


Deploy a preview, test it, and then promote it. `.vercelignore` leaves out private
files and the MP3 library. Previews that use the same settings also use the real
accounts and memories.

## Tests

`tests/test_postgres.py` runs only when `TEST_DATABASE_URL` names a **disposable**
PostgreSQL database, because it deletes tables.
