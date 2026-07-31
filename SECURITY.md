# Security

## Private configuration

Never commit `.env`, `.env.local`, `instance/`, a runtime SQLite database, or
uploaded photographs. If a Gemini key or Flask secret is exposed, revoke or
rotate it before continuing.

Production deployments should provide:

- A long, unpredictable `SECRET_KEY`.
- `SESSION_COOKIE_SECURE=true` when the public URL uses HTTPS.
- `GEMINI_API_KEY` through the hosting provider's secret settings.
- Persistent private storage for `DATABASE_PATH` and `UPLOAD_FOLDER`.

## Accounts and data

Passwords are stored as salted hashes, but the runtime database is still
sensitive because it contains email addresses and user memories. Back it up
privately and restrict filesystem access to the application process.

The current SQLite and local-upload design is appropriate for a small,
single-instance deployment. A multi-instance public service should move account
and memory data to a managed database and photographs to private object storage.

## Reporting a vulnerability

Do not include passwords, API keys, private photographs, or a copy of the
runtime database in a public issue. Contact the repository publisher through a
private channel they designate before making technical details public.
