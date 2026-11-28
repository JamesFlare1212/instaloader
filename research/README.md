# Camoufox browser archive experiment

Windows setup (Python 3.11+):

```powershell
.\research\deploy-camoufox.ps1
$python = "$HOME\.instaloader-camoufox\venv\Scripts\python.exe"
& $python .\research\camoufox_archive.py rrrruo_chu --limit 2 --scrolls 3
```

Sign in in the browser, then press Enter in the terminal. One account, one persistent profile (`~/.instaloader-camoufox/profile`). Do not share this directory. The driver launches the installed Camoufox binary directly via Playwright Firefox, without the Python launcher's identity generator. It does not rotate fingerprints, proxies or accounts. Site challenges and rate limits are not retried with a new identity. There is no alternative browser backend. An older browser profile is not imported.

Output: `~/.instaloader-camoufox/archive/<username>/` (override with `--output`). Profile, posts, Reels, Stories and Highlights are best-effort discoveries rather than a full mirror. The driver reads page-provided metadata and streams permitted media through Firefox's page fetch without credentials. Browser policy, including CORS, still applies. Refused, partial or segmented media is not assembled or silently fetched by Python. Inspect `report.json` and each `item.json`. Limits apply to links per grid and highlight groups, not the number of carousel or story items.

`item.json` is the index for the current observation. `slides` records each page position, media ID (when available), and its files by role: `image`, `video`, or `poster`. Compare snapshots by media ID, not by position or by globbing the output directory. Files from prior runs are not deleted. `matches_page` applies to the observed item only, not to historical versions or collection discovery; `partial` means a known count mismatch or missing asset, and `count_unknown` means a carousel has no declared count. A redirected Reels tab means unknown coverage, not zero Reels. Both the scroll budget and per-category limits can omit items.

Local regression test with the installed Camoufox binary (no Instagram login required):

```powershell
& $python -B -m unittest discover -s research -v
```
