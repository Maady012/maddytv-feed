# maddytv-feed

Personal TV feed data for a private Android app.

- `scraper.py` refreshes the feed and is run by GitHub Actions.
- `feed.b64` is an encoded payload consumed by the app (internal format).
- Workflow: `.github/workflows/update.yml` (every 3 hours + manual run).

No personal data, no API keys.
