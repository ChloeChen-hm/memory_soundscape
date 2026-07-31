# Contributing

Thank you for helping improve Memory Soundscape.

## Development setup

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

Keep account and memory tests isolated in temporary databases. Add explanatory
comments where logic, security boundaries, or data flow would otherwise be
unclear; avoid comments that only repeat the code.

## Assets and privacy

Do not commit API keys, session secrets, email addresses, user databases,
uploaded photographs, or other personal data. Do not add media unless its
redistribution rights have been verified and documented in `ASSETS.md`.

MP3 files intentionally accepted for distribution should use Git LFS. Review
the staged file list before every commit to ensure ignored local data has not
been force-added.

## Licensing

This repository preparation does not select a software license or assert
ownership. Before accepting outside contributions, the publisher should choose
and add an appropriate license and contribution policy.
