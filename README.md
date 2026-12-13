# URL DOWNLOADER BOT

SQLite WAL Telegram video downloader bot (`aiogram 3` + `yt-dlp` + `ffmpeg`) tuned for **4 vCPU / 8 GB RAM / 10 GB storage**.

- **Owner Support:** `@Advik_prakashh`
- **Default Force Join:** `https://t.me/thebotcore`

## Key Features
- **Resolution Caps:** YouTube Shorts capped at **≤ 480p**; Instagram, Facebook (≤ 5 min), Pinterest & Snapchat capped at **≤ 720p** (all ≤ 45 MB)
- **72-Hour Instant Video Cache:** Caches uploaded Telegram `file_id`s for 72 hours (zero extra local disk usage!)—duplicate links return instantly
- **Live Progress Bar:** Real-time Fetching → Downloading (% + MB + speed) → Merging → Uploading (% + MB) progress updates
- **5-Min Auto-Delete + Banner Notice:** Automatically deletes sent videos after 5 minutes and posts a "Video Auto-Deleted" notice with the bundled `assets/video_deleted.png` banner (customizable live in `/admin` → `🖼 Delete Banner`)
- **Owner Controls:** `/admin`, `/stats`, `/proxies` (auto-check & auto-remove after 3 fails), `/ytcookies` (YouTube-only cookies), `/fsub`, `/broadcast`, `/settings`, `/users`, `/cleandisk`
