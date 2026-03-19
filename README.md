# ✦ Blink.MBTI Backend

The API server for Blink.MBTI — a Telegram Mini App that reveals your emotional blueprint through MBTI + attachment style analysis.

## What This Does

- Receives quiz answers from the Mini App
- Computes MBTI type + attachment style using a 10-question algorithm
- Generates personalized emotional profiles using GPT-4o
- Handles Telegram Stars payments for compatibility reports
- Manages user accounts, blink codes, and referrals

---

## 🚀 Quick Start (Local Development)

### Prerequisites

You need these installed on your computer:
- **Docker Desktop** — [Download here](https://www.docker.com/products/docker-desktop/)
- **Git** — [Download here](https://git-scm.com/downloads)

### Step 1: Get the code

```bash
git clone <your-repo-url>
cd blink-backend
```

### Step 2: Set up environment variables

```bash
cp .env.example .env
```

Open `.env` in any text editor and fill in:
- `OPENAI_API_KEY` — Get one from [OpenAI Platform](https://platform.openai.com/api-keys)
- `BOT_TOKEN` — Get one from [@BotFather](https://t.me/BotFather) on Telegram
- Leave `ENV=development` and `SKIP_AUTH=true` for local testing

### Step 3: Start everything

```bash
docker-compose up --build
```

This starts three services:
1. **PostgreSQL** (database) on port 5432
2. **Redis** (cache) on port 6379
3. **Blink API** on port 8000

Wait until you see `Blink.MBTI Ready` in the logs.

### Step 4: Test it

Open your browser to: http://localhost:8000/health

You should see:
```json
{"api": "ok", "database": "ok", "redis": "ok"}
```

Run the test script:
```bash
pip install httpx
python scripts/test_api.py
```

### Step 5: Stop

Press `Ctrl+C` in the terminal, or run:
```bash
docker-compose down
```

---

## 🚂 Deploy to Railway

### Step 1: Create a Railway account

1. Go to [railway.app](https://railway.app)
2. Sign up with GitHub

### Step 2: Create a new project

1. Click **"New Project"**
2. Choose **"Deploy from GitHub repo"**
3. Select your blink-backend repository
4. Railway will detect the Dockerfile automatically

### Step 3: Add PostgreSQL

1. In your project, click **"+ New"**
2. Select **"Database" → "PostgreSQL"**
3. Railway automatically sets `DATABASE_URL`

### Step 4: Add Redis

1. Click **"+ New"** again
2. Select **"Database" → "Redis"**
3. Railway automatically sets `REDIS_URL`

### Step 5: Set environment variables

1. Click on your API service
2. Go to **"Variables"** tab
3. Add these variables:

| Variable | Value |
|----------|-------|
| `OPENAI_API_KEY` | Your OpenAI API key |
| `BOT_TOKEN` | Your Telegram bot token |
| `ENV` | `production` |
| `SKIP_AUTH` | `false` |
| `API_BASE_URL` | Your Railway domain (e.g., `https://blink-api-production.up.railway.app`) |
| `MINI_APP_URL` | Your Mini App URL (e.g., `https://t.me/YourBot/app`) |

⚠️ **IMPORTANT**: Never set `SKIP_AUTH=true` in production!

### Step 6: Run the database migration

1. Go to your PostgreSQL service in Railway
2. Click **"Data"** tab
3. Open the **"Query"** tab
4. Copy the contents of `migrations/001_initial.sql` and paste it
5. Click **"Run Query"**

### Step 7: Get your domain

1. Click on your API service
2. Go to **"Settings" → "Networking"**
3. Click **"Generate Domain"**
4. Copy the domain URL

---

## 🤖 BotFather Webhook Setup

After deploying, you need to tell Telegram where to send webhook events.

### Step 1: Set the webhook

Open this URL in your browser (replace the values):

```
https://api.telegram.org/bot<YOUR_BOT_TOKEN>/setWebhook?url=<YOUR_API_URL>/api/webhook/telegram
```

For example:
```
https://api.telegram.org/bot123456:ABC.../setWebhook?url=https://blink-api.up.railway.app/api/webhook/telegram
```

### Step 2: Verify it worked

Open this URL:
```
https://api.telegram.org/bot<YOUR_BOT_TOKEN>/getWebhookInfo
```

You should see `"url"` pointing to your API and no errors.

### Step 3: Set up the Mini App

1. Message @BotFather on Telegram
2. Send `/newapp` (or `/editapp` if updating)
3. Select your bot
4. Set the Web App URL to your frontend URL

---

## 📋 Environment Variables Reference

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `DATABASE_URL` | Yes | localhost | PostgreSQL connection string |
| `REDIS_URL` | Yes | localhost | Redis connection string |
| `OPENAI_API_KEY` | Yes | — | OpenAI API key for GPT-4o |
| `BOT_TOKEN` | Yes | — | Telegram Bot token |
| `WEBHOOK_SECRET` | No | — | Extra webhook verification |
| `ENV` | No | `production` | `development` or `production` |
| `SKIP_AUTH` | No | `false` | Auth bypass (dev only!) |
| `API_BASE_URL` | No | localhost | Public API URL |
| `MINI_APP_URL` | No | — | Mini App launch URL |

---

## ✅ Testing Checklist

After deploying, verify these work:

- [ ] `GET /health` returns `{"api": "ok", "database": "ok", "redis": "ok"}`
- [ ] Send `/start` to your bot → get Mini App button
- [ ] Open Mini App → loads without errors
- [ ] Complete quiz → get MBTI result with profile
- [ ] Blink code is generated (BLINK-XXXXXX format)
- [ ] Profile includes GPT-generated content (description, love letter, etc.)
- [ ] User lookup by blink code works
- [ ] Compat report invoice creates successfully
- [ ] Payment flow works with Telegram Stars (test in Telegram)
- [ ] Compat report generates after payment
- [ ] Retry works for failed reports
- [ ] History endpoint returns past reports

---

## 📁 Project Structure

```
blink-backend/
├── app/
│   ├── main.py           — FastAPI app, startup/shutdown
│   ├── config.py         — Environment variables
│   ├── database.py       — PostgreSQL connection pool
│   ├── redis_client.py   — Redis + cache helpers
│   ├── auth.py           — Telegram HMAC verification
│   ├── models.py         — Request/response schemas
│   ├── algorithm.py      — MBTI + attachment computation
│   ├── gpt.py            — GPT-4o profile/report generation
│   ├── mbti_data.py      — 64 personality profiles + 256 compat pairs
│   └── routes/
│       ├── user.py       — User init, submit, lookup, retest
│       ├── compat.py     — Compat invoice, status, retry, history
│       └── webhook.py    — Telegram webhook handler
├── migrations/
│   └── 001_initial.sql   — Database schema + seed data
├── scripts/
│   ├── seed_profiles.py  — Seed personality profiles
│   └── test_api.py       — API test script
├── Dockerfile
├── docker-compose.yml
├── railway.toml
├── requirements.txt
└── .env.example
```

---

## 🔧 Development Tips

### Run without Docker

```bash
# Start PostgreSQL and Redis separately, then:
pip install -r requirements.txt
ENV=development SKIP_AUTH=true uvicorn app.main:app --reload --port 8000
```

### View API docs

With the server running, open: http://localhost:8000/docs

### Check logs

```bash
docker-compose logs -f api
```

### Reset the database

```bash
docker-compose down -v  # Removes all data
docker-compose up --build
```
