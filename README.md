<div align="center">

<!-- Header Banner (SVG with built-in CSS gradient & animation) -->
<img src="https://capsule-render.vercel.app/api?type=waving&color=0:0F172A,50:312E81,100:7C3AED&height=210&section=header&text=Video%20Encoder%20Bot&fontSize=50&fontColor=ffffff&fontAlignY=38&desc=Encode.%20Compress.%20Merge.%20High-Scale%20Telegram%20Media%20Processing.&descAlignY=62&descSize=16&animation=fadeIn" width="100%" alt="Video Encoder Bot Banner" />

<br/>

<!-- Tech Stack Badges -->
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![Kurigram](https://img.shields.io/badge/Kurigram-MTProto-26A5E4?style=for-the-badge&logo=telegram&logoColor=white)](https://telegram.org/)
[![FFmpeg](https://img.shields.io/badge/FFmpeg-H.264%20%7C%20H.265%20%7C%20AV1-007808?style=for-the-badge&logo=ffmpeg&logoColor=white)](https://ffmpeg.org/)
[![MongoDB](https://img.shields.io/badge/MongoDB-Motor-47A248?style=for-the-badge&logo=mongodb&logoColor=white)](https://www.mongodb.com/)
[![Docker](https://img.shields.io/badge/Docker-Ready-2496ED?style=for-the-badge&logo=docker&logoColor=white)](https://www.docker.com/)
[![Heroku](https://img.shields.io/badge/Deploy-Heroku-430098?style=for-the-badge&logo=heroku&logoColor=white)](https://www.heroku.com/)

<!-- Dynamic GitHub Repo Stats Badges -->
[![GitHub Stars](https://img.shields.io/github/stars/LordWader1/encoder-bot?style=for-the-badge&logo=github&color=F59E0B)](https://github.com/LordWader1/encoder-bot/stargazers)
[![GitHub Forks](https://img.shields.io/github/forks/LordWader1/encoder-bot?style=for-the-badge&logo=github&color=3B82F6)](https://github.com/LordWader1/encoder-bot/network/members)
[![GitHub Issues](https://img.shields.io/github/issues/LordWader1/encoder-bot?style=for-the-badge&logo=github&color=EF4444)](https://github.com/LordWader1/encoder-bot/issues)
[![GitHub License](https://img.shields.io/github/license/LordWader1/encoder-bot?style=for-the-badge&color=10B981)](https://github.com/LordWader1/encoder-bot/blob/main/LICENSE)

<p>
  <strong>A production-ready, asynchronous Telegram Video Encoder, Compressor, and Media Processing Bot.</strong><br/>
  Built with <strong>Python 3.11+</strong>, <strong>Kurigram</strong>, <strong>FFmpeg / FFprobe</strong>, and <strong>MongoDB (Motor)</strong>.
</p>

<a href="https://heroku.com/deploy?template=https://github.com/LordWader1/encoder-bot">
  <img src="https://www.herokucdn.com/deploy/button.svg" alt="Deploy to Heroku" height="40" />
</a>

<br/><br/>

<p>
  <a href="#-key-features">Features</a> •
  <a href="#-media-pipeline">Pipeline</a> •
  <a href="#-complete-command-list">Commands</a> •
  <a href="#-installation--setup">Setup</a> •
  <a href="#%EF%B8%8F-heroku--docker-deployment">Deploy</a> •
  <a href="#-usage-guides">Guides</a> •
  <a href="#%EF%B8%8F-environment-variables-reference">Config</a>
</p>

</div>

---

## ⚡ Media Pipeline

```mermaid
flowchart LR
    A["📥 Input Source<br/>Telegram Media · /ddl · /batch · /merge"] --> B["🛡️ Guards & Quotas<br/>Force-Sub · SSRF Check · Rate Limit"]
    B --> C["🔎 FFprobe Analysis<br/>Streams · Codecs · Duration"]
    C --> D["🎛️ Interactive Menu<br/>Video · /af Audio · Subtitles · Watermark"]
    D --> E["⚙️ Async FFmpeg Worker<br/>HW Accel / SW Fallback · Live Progress"]
    E --> F["📤 Smart Delivery<br/>Group · Private · Ask Mode"]
```

---

## ✨ Key Features

<table>
  <tr>
    <td width="50%" valign="top">
      <h3>🎬 Video Encoding Engine</h3>
      H.264 (<code>libx264</code>), H.265 (<code>libx265</code>), and AV1 (<code>libsvtav1</code> with auto <code>libaom-av1</code> / <code>librav1e</code> fallback). Supports MP4/MKV/AVI, CRF (presets + custom), CBR/VBR bitrates, UltraFast–VerySlow presets, 8-bit & true 10-bit, no-upscale resolution scaling, Aspect Ratio (<code>Source</code> / <code>16:9</code>), Reframe reference frames (<code>Pass</code> / <code>4</code> / <code>8</code> / <code>16</code>), FastStart MP4, HW acceleration (<code>nvenc</code>, <code>qsv</code>, <code>vaapi</code>, incl. AV1) with software fallback, and output size estimation.
    </td>
    <td width="50%" valign="top">
      <h3>🔊 Audio & <code>/af</code> Track Manager</h3>
      AAC, AC3, OPUS, MP3, FLAC, stream copy, or audio removal. Configure custom bitrate, sample rate, channels (Mono, Stereo, 5.1), volume, and positive/negative sync adjustments, plus interactive stream reordering and default track selection.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>💬 Subtitles & Force Subtitle</h3>
      Supports SRT, ASS, SSA, and VTT; soft-copy (auto-skipping incompatible bitmap streams in MP4), burn-in hardcoding, stream extraction, external subtitle uploads, and persistent per-user/global Force Subtitle preferences.
    </td>
    <td width="50%" valign="top">
      <h3>🏷️ Watermarks & Metadata</h3>
      Static or moving text and image watermarks with opacity, font size, position, margins, and display time windows—alongside custom output file renaming (<code>/rename</code>, menu button, <code>/ddl url | name</code>), custom upload thumbnails (<code>/setthumb</code>, <code>/viewthumb</code>, <code>/delthumb</code>, and per-job upload), and full metadata editing/stripping.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>🌐 <code>/ddl</code>, <code>/batch</code> & <code>/merge</code></h3>
      SSRF-protected HTTP/HTTPS downloads with redirect validation and live progress bars, quota-enforced batch queues, and interactive video concatenation (<code>Fast Stream Copy</code> with automatic normalized <code>Re-Encode</code> fallback).
    </td>
    <td width="50%" valign="top">
      <h3>⚡ High-Scale Architecture</h3>
      Motor MongoDB connection pooling (<code>pool=5..100</code>), short-TTL settings/admin/group caching, throttled <code>last_active</code> writes, streaming cursor broadcasts (<code>batch_size=500</code>), sliding-window rate limiting, max queue depth protection, and periodic temp/session cleanup.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>💎 Free, Premium & Dynamic Limits</h3>
      Atomic daily quota tracking across PMs, groups, <code>/ddl</code>, and <code>/batch</code>. Edit tier limits and per-function access controls live via <kbd>/admin</kbd> or <kbd>/limits</kbd> without redeploying.
    </td>
    <td width="50%" valign="top">
      <h3>🔐 Access, Roles & Group Control</h3>
      Live toggles for <strong>Bot PM Tasks</strong>, <strong>Inline Mode</strong>, and <strong>Group Mode</strong>; owner-editable per-admin permissions; <kbd>/authorize</kbd> & <kbd>/groupsettings</kbd> delivery modes (group, private, ask); callback owner protection; and multi-channel Force Subscription.
    </td>
  </tr>
</table>

---

## 🖼️ Feature Screenshots

<table>
  <tr>
    <td width="50%" align="center">
      <br/>
      <em>[Screenshot: Interactive Encoding Menu &amp; FFprobe Media Summary]</em>
      <br/><br/>
      <sub><strong>Encoding Dashboard &amp; Media Inspection</strong></sub>
    </td>
    <td width="50%" align="center">
      <br/>
      <em>[Screenshot: Audio Track Rearrangement (/af) Inline Keyboard]</em>
      <br/><br/>
      <sub><strong>Interactive Audio Track Manager (<code>/af</code>)</strong></sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <br/>
      <em>[Screenshot: Admin Dashboard (/admin) &amp; Live System Metrics]</em>
      <br/><br/>
      <sub><strong>Admin Control Panel &amp; Live Metrics</strong></sub>
    </td>
    <td width="50%" align="center">
      <br/>
      <em>[Screenshot: Authorized Group Encoding &amp; Delivery Modes]</em>
      <br/><br/>
      <sub><strong>Group Authorization &amp; Delivery Modes</strong></sub>
    </td>
  </tr>
</table>

---

## 🛠️ Technology Stack

| Layer | Technologies |
|---|---|
| **Core Runtime** | Python 3.11+ (`asyncio` non-blocking architecture) |
| **Telegram Client** | Kurigram + KuriCrypt (MTProto Layer 234, native colored inline buttons, up to ~2 GB transfers, Inline Mode) |
| **Media Engine** | FFmpeg & FFprobe (non-blocking subprocesses with `-progress pipe:1`) |
| **Database** | MongoDB & Motor (async connection pooling & atomic quota updates) |
| **Utilities** | `aiohttp`, `psutil`, `Pillow`, `python-dotenv`, `speedtest-cli` |
| **Deployment** | Heroku (`Procfile`, `app.json`, `runtime.txt`) & Docker (`Dockerfile`) |

---

## 📋 Complete Command List

### 👤 User Commands
| Command | Description |
|---|---|
| `/start` | Welcome message and interactive home menu |
| `/help` | Full command list and feature guide |
| `/encode` | Encode replied video or document |
| `/dl` | Download and encode replied Telegram media |
| `/ddl <url>` | Download and encode from a direct HTTP/HTTPS URL |
| `/batch` | Interactive batch queue for multiple files and URLs |
| `/merge` | Merge multiple videos/URLs into one output video |
| `/af` | Rearrange, set default, or remove audio tracks |
| `/settings` | Configure persistent personal encoding defaults |
| `/mystats` | View daily usage, remaining quota, and membership tier |
| `/status` | Display CPU, RAM, Disk, uptime, workers, and queue |
| `/queue` | Display active and pending encoding jobs |
| `/cancel [job_id]` | Cancel an active or queued job |
| `/speedtest` | Measure server download, upload, and latency |
| `/id` | Display your User ID, Chat ID, and Group ID |
| `/groupinfo` | Display group authorization and bot permissions |

### 👥 Group Commands
| Command | Description |
|---|---|
| `/authorize` | Authorize the current group *(Bot Admins only)* |
| `/unauthorize` | Revoke group authorization with confirmation *(Bot Admins only)* |
| `/groupsettings` | Configure group delivery mode, codecs, formats, and limits |
| `/groups` | List all authorized groups *(Bot Admins only)* |

### 👑 Admin Commands
| Command | Description |
|---|---|
| `/admin` | Open the interactive Admin Dashboard |
| `/users` | Search, ban/unban, inspect, or reset user quotas |
| `/limits` | Dynamically edit Free & Premium limits |
| `/forcesub` | Manage mandatory subscription channels and message |
| `/broadcast` | Broadcast text or media to users or groups |
| `/stats` | Daily, weekly, and monthly reports & compression savings |
| `/maintenance` | Toggle maintenance mode, access controls, stop/cancel jobs |
| `/access` | Open Bot PM, Inline Mode & Group access controls |
| `/pmmode [on\|off]` | Open or close Bot PM task execution for regular users |
| `/inlinemode [on\|off]` | Open or close Telegram inline mode access |
| `/restart` | Gracefully stop workers and exit for supervisor restart |

---

## 🚀 Installation & Setup

### 1. Prerequisites
- **Python 3.11+**
- **FFmpeg & FFprobe**:
  - **Ubuntu / Debian:** `sudo apt update && sudo apt install -y ffmpeg`
  - **macOS:** `brew install ffmpeg`
  - **Windows:** Download from [gyan.dev](https://www.gyan.dev/ffmpeg/builds/) and add `bin/` to your system `PATH`.
- **MongoDB**: Create a free cluster on [MongoDB Atlas](https://www.mongodb.com/atlas) and copy your `MONGO_URI`.
- **Telegram Credentials**: Get `API_ID` & `API_HASH` from [my.telegram.org](https://my.telegram.org), and `BOT_TOKEN` from [@BotFather](https://t.me/BotFather).

### 2. Local Installation
```bash
git clone [https://github.com/LordWader1/encoder-bot.git](https://github.com/LordWader1/encoder-bot.git)
cd encoder-bot
python -m venv venv
# Windows: venv\Scripts\activate
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env with your API_ID, API_HASH, BOT_TOKEN, MONGO_URI, OWNER_ID
python bot.py
```

---

## ☁️ Heroku & Docker Deployment

> [!IMPORTANT]
> **MTProto File Limits & Heroku Dyno Specs:**
> - **File Size Ceiling:** Kurigram uses MTProto, supporting transfers up to ~2,000 MiB (~2 GB). The default `1800` MB limit stays safely under this cap.
> - **Dyno RAM & Low-Memory Mode:** Heroku Eco/Basic dynos have **512 MB RAM** and Standard-2X dynos have **1,024 MB RAM** with ephemeral `/tmp` storage. When `LOW_MEMORY_MODE=auto` (default), the bot automatically reads container cgroup memory limits, caps concurrent FFmpeg jobs (`1` on <=1.5 GB dynos), limits SVT-AV1/x265/x264 lookahead & thread pools (`-threads 1`, `lp=1:lookahead=4`), bounds Kurigram/MongoDB caches, and trims freed arenas (`MALLOC_ARENA_MAX=2` + `malloc_trim`). For heavy 4K/multi-worker workloads, prefer a VPS or higher-RAM dyno.

### Option A: One-Click Deploy to Heroku
Click the button below to deploy directly using `app.json` (remember to enable the `worker` dyno in the **Resources** tab after deployment):

<p align="left">
  <a href="https://heroku.com/deploy?template=https://github.com/LordWader1/encoder-bot">
    <img src="https://www.herokucdn.com/deploy/button.svg" alt="Deploy to Heroku" />
  </a>
</p>

### Option B: Deploy via Heroku CLI + Buildpacks
1. Log in and create your app via the [Heroku CLI](https://devcenter.heroku.com/articles/heroku-cli):
   ```bash
   heroku login
   heroku create my-video-encoder-bot
   ```
2. Add the **FFmpeg buildpack BEFORE Python**:
   ```bash
   heroku buildpacks:add [https://github.com/jonathanong/heroku-buildpack-ffmpeg-latest.git](https://github.com/jonathanong/heroku-buildpack-ffmpeg-latest.git)
   heroku buildpacks:add heroku/python
   ```
3. Set required Config Vars:
   ```bash
   heroku config:set API_ID=12345678 API_HASH=your_hash BOT_TOKEN=your_token MONGO_URI="your_mongo_uri" OWNER_ID=123456789 BOT_USERNAME=YourBotUsername
   ```
4. Push and scale the `worker` dyno (`Procfile` uses `worker`, not `web`):
   ```bash
   git push heroku main
   heroku ps:scale worker=1
   heroku logs --tail
   ```

### Option C: Docker Deployment (VPS or Heroku Container Registry)
```bash
docker build -t encoder-bot .
docker run -d --env-file .env --name encoder-bot encoder-bot
```

---

## 🤖 BotFather Configuration

1. Open `@BotFather` → <kbd>/mybots</kbd> → select your bot.
2. **Inline Mode:** **Bot Settings → Inline Mode → Turn on** *(required for `@YourBotUsername` inline queries)*.
3. **Group Privacy:** **Bot Settings → Group Privacy → Turn off** for seamless media/reply handling in groups *(or keep enabled since all commands start with `/`)*.
4. **Allow Groups:** Ensure **Bot Settings → Allow Groups** is enabled.

---

## 🔐 Usage Guides

<details>
<summary><strong>👥 Group Authorization</strong></summary>

1. Add the bot to your Telegram group or supergroup (grant admin rights for clean message management).
2. A bot owner or authorized bot admin runs `/authorize` inside the group.
3. Group admins run `/groupsettings` to configure delivery mode (`Group`, `Private`, or `Ask`), allowed codecs/formats, and per-group limits.
4. To revoke access, a bot admin runs `/unauthorize` and confirms.

</details>

<details>
<summary><strong>📢 Force Subscription Setup</strong></summary>

1. Add your bot as an **Administrator** in your required public or private Telegram channel(s).
2. Run `/forcesub` (or `/admin` → **Force Sub**).
3. Tap **Add Channel** and send: `channel_id | invite_url | button_label`.
4. Tap **Force Sub: Disabled** to toggle it **Enabled**.
5. For group-specific force subscription, configure it inside `/groupsettings`.

</details>

<details>
<summary><strong>🎛️ Admin Panel, Live Limits, Roles & Access Controls</strong></summary>

- **Dashboard:** Run `/admin` for the full control panel.
- **Free/Premium Limits:** Open **Free/Prem Limits** (or `/limits`) to edit file size, daily job count, concurrency, batch size, max video duration (`free_max_duration_sec`), and allowed codecs (`H.264`, `H.265`, `AV1`) / formats / resolutions live in MongoDB.
- **Normal User Function Limits:** Inside `/limits` → **🎛️ Free Functions**, toggle individual features for free users: `/ddl`, `/batch`, `/merge`, `/af`, Subtitles, Watermark, Metadata, Advanced Settings, 10-bit Encoding, Custom Resolution, plus **Free Conc** (strict 1-task default) and **Free Merge** clip limits.
- **Bot PM & Inline Access:** Inside `/admin` → **Access & Maint** (or `/access`, `/pmmode [on|off]`, `/inlinemode [on|off]`), admins with `manage_access` can close Bot PM tasks (restricting regular users to authorized groups) or toggle Inline Mode live.
- **Admin Roles & Permissions:** Under `/admin` → **Admin Roles**, the Owner can add/remove `super_admin` or `moderator` accounts and toggle granular permissions (including `manage_access`).
- **Premium Management:** Use **Users** or **Premium** in `/admin` to grant timed (e.g., 30 days), extended, or permanent premium access, or revoke it.

</details>

---

## ⚙️ Environment Variables Reference

See [`.env.example`](.env.example) for the complete template.

| Variable | Description | Default |
|---|---|---|
| `API_ID`, `API_HASH`, `BOT_TOKEN` | Telegram MTProto & BotFather credentials | `Required` |
| `MONGO_URI`, `DATABASE_NAME` | MongoDB connection string & DB name | `video_encoder` |
| `OWNER_ID`, `ADMIN_IDS` | Owner ID and comma-separated initial admin IDs | `Required` |
| `BOT_USERNAME`, `LOG_CHANNEL` | Bot username (without `@`) and optional log channel ID | `Optional` |
| `TEMP_DIR`, `TIMEZONE` | Temp processing folder and daily quota reset timezone | `/tmp/video_encoder`, `UTC` |
| `FREE_MAX_FILE_SIZE_MB`, `FREE_DAILY_FILE_LIMIT`, `FREE_MAX_CONCURRENT_JOBS`, `FREE_MAX_BATCH_SIZE` | Initial Free tier defaults (editable live in `/limits`) | `1800`, `5`, `1`, `5` |
| `PREMIUM_MAX_FILE_SIZE_MB`, `PREMIUM_DAILY_FILE_LIMIT`, `PREMIUM_MAX_CONCURRENT_JOBS`, `PREMIUM_MAX_BATCH_SIZE` | Initial Premium tier defaults (`0` = unlimited daily) | `1800`, `0`, `2`, `10` |
| `GROUP_MODE_ENABLED`, `GROUP_AUTH_REQUIRED`, `GROUP_DELIVERY_MODE`, `GROUP_MAX_CONCURRENT_JOBS` | Group mode & delivery defaults | `True`, `True`, `ask`, `2` |
| `PM_MODE_ENABLED`, `INLINE_MODE_ENABLED` | Initial Bot PM task & Inline mode availability | `True`, `True` |
| `MAX_CONCURRENT_JOBS`, `MAX_FFMPEG_PROCESSES`, `MAX_ENCODING_DURATION` | Global worker & FFmpeg concurrency limits | `1`, `1`, `7200` |
| `LOW_MEMORY_MODE`, `FFMPEG_THREADS`, `BOT_WORKERS` | Cgroup-aware low-RAM encoder/worker caps (`0` = auto threads) | `auto`, `0`, `4` |
| `MAINTENANCE_MODE` | Start bot in maintenance mode | `False` |

---

## 🧪 Running Tests

```bash
pip install -r requirements.txt
pytest -v
```

---

## 🩺 Troubleshooting

| Issue | Resolution |
|---|---|
| **FFmpeg not found** | Ensure the FFmpeg buildpack is listed **before** `heroku/python` (`heroku buildpacks`), or deploy via `Dockerfile`. |
| **Heroku `Error R14` (Memory quota exceeded)** | Keep `LOW_MEMORY_MODE=auto`, `MAX_CONCURRENT_JOBS=1`, `MAX_FFMPEG_PROCESSES=1`, and `MALLOC_ARENA_MAX=2` set; lower resolution (e.g., 720p) or switch codec (`H.264`/`H.265`) for very large 1080p+ inputs on 512 MB–1 GB dynos. |
| **Bot silent in group** | Verify the group is authorized with `/authorize` and inspect permissions with `/groupinfo`. |
| **Private delivery fails in groups** | Telegram blocks bots from DMing users who haven't started them first—have users tap the **Start Bot Privately** link. |
| **MongoDB connection timeout** | Whitelist `0.0.0.0/0` in MongoDB Atlas Network Access for Heroku's dynamic IPs. |

---

## 🔒 Security Notes

> [!CAUTION]
> Never commit `.env` or `*.session` files to version control.

- **SSRF Protection:** `/ddl` and `/batch` validate URLs to block `localhost`, loopback, private RFC1918 ranges, link-local metadata (`169.254.169.254`), and unsafe redirects.
- **Safe Subprocess Execution:** FFmpeg always runs via `asyncio.create_subprocess_exec` without `shell=True`, with strictly whitelisted custom parameters.
- **Callback Ownership:** Inline callbacks verify job ownership and admin authorization to prevent tampering in group chats.

<div align="center">

<br/>

<sub><strong>Video Encoder Bot</strong> · Powered by Python, Kurigram, FFmpeg &amp; MongoDB</sub>

<img src="https://capsule-render.vercel.app/api?type=waving&color=0:7C3AED,50:312E81,100:0F172A&height=100&section=footer" width="100%" alt="Footer Wave" />

</div>
