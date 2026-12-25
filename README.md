# maddytv-feed

Personal TV feed data + web player.

- **Web app:** https://maady012.github.io/maddytv-feed/ (open on phone, "Add to Home screen")
- `index.html`, `app.js`, `style.css` — the web player. It decodes `feed.b64` in the browser and plays channels (HLS via hls.js, ClearKey DASH via Shaka Player from free CDNs). EPG "Now / Next" comes from the same feed.
- `feed.b64` — encoded payload (internal format) shared by the web app and the Android app.
- `scraper.py` — refreshes the feed from the phone via Termux, then commit/push to update the site.
- `.github/workflows/update.yml` — manual-only refresh workflow (scheduled runs disabled; the channel directory blocks non-India datacenter IPs).

No personal data, no API keys.
