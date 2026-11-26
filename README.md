# ReelForge: automatic AI Reels with one-tap approval

ReelForge makes short vertical videos for Instagram on a schedule, sends each one to you on
Telegram, and posts it to Instagram when you tap **Approve**. Your only job is that tap. You can also review and approve on the web: open
`https://<your-app>/review/` (works on your phone), or skip Telegram entirely.

```
Celery Beat (days and time set on the Settings page)
  └─ Claude picks a topic from your themes, writes hook, scenes, voiceover, caption, hashtags
       └─ Claude reviews its own script (score + fact check), rewrites up to 2x if weak
            ├─ ElevenLabs voiceover (with word timings)
            └─ each scene is its own job:
                 provider (Veo → Kling → Runway → Luma, or Pixabay/Pexels stock) → download
                 → automatic checks (vertical, resolution, length, black frames)
                 → Claude looks at 3 frames; bad clip = better prompt + regenerate
                 → failures retry, then fall back to the next provider
       └─ when every scene is ready: FFmpeg assembles 1080x1920 H.264 with burned-in
          word-by-word captions, scene titles and quiet background music; final checks
            └─ Telegram: video + caption + [✅ Approve & post] [✏️ Reject with note] [🔁 Redo]
                 ├─ Approve → Instagram Graph API publishes the Reel → you get the link
                 └─ Reject + note → Claude revises; only scenes that changed are regenerated
```

Safety nets: per-video and weekly spending caps pause the pipeline and message you; a watchdog
re-starts work lost in a crash or deploy; optional auto-approve after N hours; Django admin is a
backup approval screen with preview, redo, resume and retry-publish buttons.

## What it costs to run (rough)

| Item | Approx. |
|---|---|
| Railway (web + worker + beat + Postgres + Redis) | $10-20 / month |
| Claude (Sonnet writes + reviews, Haiku checks ~6-8 clips) | about $0.05-0.15 / video |
| ElevenLabs voice (~500 characters) | ~$0.15 / video on Creator plan |
| AI video clips, 6 scenes x 5-8 s | $3-10 / video depending on provider |
| Stock-footage style (Pixabay / Pexels) | free clips |
| Cloudflare R2 storage | effectively free at this volume |

At 3 videos a week in AI-clip style expect roughly $50-130 a month. The caps in Channel
settings (default $15 per video, $40 per 7 days) stop spending before it runs away. Tune the
`COST_*_PER_SEC` values in your env to match your actual plans.

## Settings page

Almost everything is managed at `https://<your-app>/settings/` (log in with your admin user):
- **Channel, voice & schedule**: niche, tone, style, length, provider order, ElevenLabs voice ID,
  speed, stability, similarity, style and speaker boost, which days and what time videos are made,
  caption footer and hashtags, quality thresholds, spending caps, auto-approve.
- **Topics**: the themes Claude picks from, with weights.
- **API keys & services**: every API key and model setting below. Keys are stored encrypted
  (derived from `DJANGO_SECRET_KEY`, so keep that stable) and shown only as `••••1234`.
  Anything you leave empty falls back to the `.env` / Railway variable of the same name.
- **Check connections**: tests each key against its service.

Only these must stay in `.env` / Railway variables because the app needs them to start:
`DJANGO_SECRET_KEY`, `DATABASE_URL`, `REDIS_URL`, `DJANGO_ALLOWED_HOSTS`, `PUBLIC_BASE_URL`,
`DJANGO_CSRF_TRUSTED_ORIGINS`, `TIME_ZONE`. The setup steps below name the env variables, but you
can paste each key into the Settings page instead.

## Setup, step by step

You need accounts for: Anthropic, at least one video source, ElevenLabs, Cloudflare (or AWS),
Telegram, Meta (Facebook/Instagram), and Railway. Collect each value into `.env.example`
names as you go.

### 1. Claude (Anthropic)
1. Go to console.anthropic.com → API Keys → Create key.
2. Add a few dollars of credit under Billing.
3. Set `ANTHROPIC_API_KEY`. By default Claude Sonnet 5.5 writes and reviews scripts and Claude
   Haiku 5.5 checks clip frames, which keeps Claude at roughly $0.05-0.15 per video. For the
   strongest writing set `CLAUDE_MODEL=claude-opus-5-5` (about twice the script cost). Every call's
   real token cost is recorded and shown per video on the review page and in admin → Cost entries.

### 2. Video clips: pick at least one
- **Google Veo** (best quality): aistudio.google.com → Get API key, on a project with billing
  enabled. Set `GEMINI_API_KEY`. Model via `VEO_MODEL`.
- **Kling**: klingai.com developer console → API keys. Set `KLING_ACCESS_KEY` and
  `KLING_SECRET_KEY` (buy a resource pack first).
- **Runway**: dev.runwayml.com → create an API key, add credits. Set `RUNWAY_API_KEY`.
- **Luma**: lumalabs.ai/dream-machine/api → key, add credits. Set `LUMA_API_KEY`.
- **Pixabay stock footage** (free, for the cheap Stock and Hybrid styles): create a free account at
  pixabay.com, then open pixabay.com/api/docs while logged in and copy the key shown there into
  Settings → *Pixabay API key* (or `PIXABAY_API_KEY`). Landscape clips are cropped to 9:16
  automatically. No attribution is required.
- **Pexels** works too if you already have a key (Pexels has paused new keys). Pixabay is tried
  first, then Pexels.

The order providers are tried is set on Settings → Channel → *Provider order*, e.g.
`veo,kling,runway,luma`. Providers without keys are skipped automatically.

Provider APIs change often. If one starts failing, its error appears on the scene in admin, and
the next provider takes over. The adapters are small files in `studio/services/providers/`.

### 3. Voice (ElevenLabs)
1. elevenlabs.io → Profile → API keys → create. Set `ELEVENLABS_API_KEY`.
2. Pick a voice in the Voice Library, copy its Voice ID, and paste it into Settings → Channel, voice & schedule →
   *ElevenLabs voice ID*. Speed, stability, similarity and style are set there too.

### 4. Storage (Cloudflare R2)
Instagram downloads the video from a public URL, so the finished files must be reachable.
1. Cloudflare dashboard → R2 → Create bucket (e.g. `reels`). Set `S3_BUCKET`.
2. Bucket → Settings → Public access → enable the **r2.dev subdomain** (or connect a custom
   domain). Put that URL in `STORAGE_PUBLIC_BASE_URL`.
3. R2 → Manage API tokens → Create token with *Object Read & Write* on that bucket. Set
   `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, and `S3_ENDPOINT_URL`
   (`https://<account-id>.r2.cloudflarestorage.com`).

AWS S3 works too: leave `S3_ENDPOINT_URL` empty and set `S3_REGION`.

### 5. Telegram bot (optional approval button)
Skip this section if you'd rather approve only on the web review page. Without a bot, finished
videos simply wait at `/review/` and nothing is sent to Telegram.

1. In Telegram, open **@BotFather** → `/newbot` → follow the prompts. Copy the token into
   `TELEGRAM_BOT_TOKEN`.
2. Send any message to your new bot. Then open
   `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser and copy `"chat":{"id": ...}`
   into `TELEGRAM_CHAT_ID`. Only this chat can approve videos.
3. Set `TELEGRAM_WEBHOOK_SECRET` to any random string of letters and digits.

Bot commands: `/new` makes a video now, `/status` lists recent videos, `/help`.

### 6. Instagram (Meta Graph API)
Posting via API needs an Instagram **Business or Creator** account linked to a Facebook Page.
1. Instagram app → Settings → Account type and tools → switch to Professional (Creator or
   Business). Then link it to a Facebook Page (Page settings → Linked accounts).
2. developers.facebook.com → My Apps → Create app → type *Business*. Add the product
   **Instagram** → *API setup with Facebook login*.
3. Open Tools → **Graph API Explorer**. Select your app, then *Get User Access Token* with
   permissions `instagram_basic`, `instagram_content_publish`, `pages_show_list`,
   `pages_read_engagement`, `business_management`.
4. Run `me/accounts?fields=name,instagram_business_account` in the Explorer. The
   `instagram_business_account.id` is your `INSTAGRAM_USER_ID`.
5. Make the token long-lived. Best: Meta Business Settings → Users → **System users** → add
   one, assign your app and Page, *Generate token* with the permissions above and
   "never expires". Put it in `INSTAGRAM_ACCESS_TOKEN`. (A normal user token expires in 60
   days; you'd have to refresh it.)
6. While the app is in Development mode it can post to accounts of people with a role on the
   app, which includes you, so no App Review is needed for your own account.

Tip: set `INSTAGRAM_DRY_RUN=true` for the first test run. Everything happens except the post.

### 7. Deploy on Railway
1. railway.com → New Project → **Deploy from GitHub repo** → pick this repo. This first service
   is **web**.
2. In the project: **+ New → Database → PostgreSQL**, and **+ New → Database → Redis**.
3. Project → Settings → **Shared Variables**: paste everything from your filled-in
   `.env.example`, plus `DATABASE_URL=${{Postgres.DATABASE_URL}}` and
   `REDIS_URL=${{Redis.REDIS_URL}}`.
4. web service → Variables: `ROLE=web`. Settings → Networking → **Generate Domain**. Put that
   URL into `PUBLIC_BASE_URL` and `DJANGO_CSRF_TRUSTED_ORIGINS`.
5. Add two more services from the same repo (+ New → GitHub Repo → same repo):
   **worker** with `ROLE=worker`, and **beat** with `ROLE=beat`. Neither needs a domain.
   Run exactly one beat service.
6. Once web is up, open its shell (service → ⋯ → *Shell*, or `railway ssh`) and run:
   ```
   python manage.py createsuperuser
   python manage.py set_telegram_webhook
   python manage.py check_setup
   ```
7. Open `https://<your-domain>/settings/`: paste your API keys, set niche, tone, style, voice,
   schedule and caps, and add the topics you want (4 starters are pre-filled).
8. Open `https://<your-domain>/review/` and press *Make a video now* (or send `/new` to your bot). A few minutes later the first video arrives for approval.

### Local run
```
cp .env.example .env    # fill in keys; STORAGE_BACKEND=local works for trying things
docker compose up --build
docker compose exec web python manage.py createsuperuser
docker compose exec web python manage.py telegram_poll   # instead of a webhook locally
```
With `STORAGE_BACKEND=local` Instagram can't fetch the file, so use `INSTAGRAM_DRY_RUN=true`.

## Choosing the look

Settings → Channel, voice & schedule → *Style*:
- **Generative**: every scene is an AI clip. Best looking, costs the most.
- **Stock**: Pixabay (or Pexels) footage picked by Claude's search queries. Nearly free.
- **Hybrid**: stock first, AI clips only where stock fails.

*Visual style* is added to every scene prompt, so set it once (e.g. "moody cinematic, teal and
orange, 35mm film grain"). Put royalty-free tracks in `assets/music/` for background music.

## Day to day
- **Schedule**: Settings → Channel, voice & schedule (default Mon/Wed/Fri at 9 AM IST). Untick
  *Make videos on schedule* to pause.
- **Approve**: open `/review/` (log in with your admin user), watch the video, edit the caption
  if you like, and press *Approve and post*. Or tap ✅ in Telegram. Either posts immediately.
  The review page also has *Reject with note*, *Redo*, *Resume*, and *Make a video now*.
- **Reject with note**: tap ✏️, reply with what to change ("hook is boring, use a question").
  Claude rewrites; unchanged scenes keep their clips, so redos are cheap. Your notes are kept
  and shown to Claude for that video's later versions.
- **Paused for budget**: you get a Telegram message (if set up) and the video shows as paused on
  the review page. Raise the cap on the Settings page, then press *Resume* on that video.
- **Auto-approve**: set *Auto approve hours* (e.g. 24) if you want posting even when you miss
  a message. 0 keeps it off.

## Code map
```
config/                 Django settings, Celery app and beat schedule
studio/models.py        ChannelConfig, ContentTheme, Video, Scene, CostEntry
studio/tasks.py         the pipeline (script → scenes → voice → assemble → approve → publish)
studio/services/llm.py  Claude: write, review, revise, frame QA (structured outputs)
studio/services/providers/  Veo, Kling, Runway, Luma, Pixabay, Pexels, fake (offline test pattern)
studio/services/media.py    FFmpeg validation, captions, assembly
studio/services/telegram.py + studio/telegram_bot.py   approval bot
studio/services/instagram.py  Reels publishing
studio/tests/           end-to-end and unit tests, all external APIs mocked
```

## Tests
```
pip install -r requirements-dev.txt
pytest
```
Needs `ffmpeg` installed. The tests run the whole pipeline end to end with Claude, ElevenLabs,
the video providers, Telegram and Instagram mocked, and check the output file is a valid Reel.
