# Deploy Capital Tracker to Render — Step-by-Step

## What you need
- A free GitHub account → https://github.com
- A free Render account → https://render.com
- This project folder

---

## STEP 1 — Push code to GitHub

### 1a. Install Git (if not installed)
- Windows: https://git-scm.com/download/win
- Mac: already installed (run `git --version` to check)

### 1b. Create a new GitHub repo
1. Go to https://github.com/new
2. Name it `capital-tracker`
3. Set to **Private** (recommended — your financial data)
4. Click **Create repository**

### 1c. Push your code
Open Terminal / Command Prompt in your project folder and run:

```bash
git init
git add .
git commit -m "Initial deploy"
git branch -M main
git remote add origin https://github.com/YOUR_USERNAME/capital-tracker.git
git push -u origin main
```

Replace `YOUR_USERNAME` with your GitHub username.

---

## STEP 2 — Create a Render account

1. Go to https://render.com
2. Click **Get Started for Free**
3. Sign up with your GitHub account (easiest — links them automatically)

---

## STEP 3 — Create a Web Service on Render

1. On the Render dashboard, click **New +** → **Web Service**
2. Click **Connect a repository** → select `capital-tracker`
3. Fill in these settings:

| Field | Value |
|-------|-------|
| Name | `capital-tracker` (or any name) |
| Region | Singapore (closest to Bangalore) |
| Branch | `main` |
| Runtime | `Python 3` |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `gunicorn app:app --bind 0.0.0.0:$PORT --workers 2 --timeout 120` |
| Instance Type | **Free** |

4. Click **Create Web Service**

---

## STEP 4 — Add a Persistent Disk (CRITICAL for SQLite)

Without this, your database resets every time Render restarts your app.

1. In your Render service, go to **Disks** in the left sidebar
2. Click **Add Disk**
3. Set:
   - **Name:** `ct-data`
   - **Mount Path:** `/data`
   - **Size:** `1 GB` (free tier allows 1GB)
4. Click **Save**

---

## STEP 5 — Add Environment Variables

1. In your Render service, go to **Environment** in the left sidebar
2. Add these variables:

| Key | Value |
|-----|-------|
| `DB_DIR` | `/data` |
| `SECRET_KEY` | (click **Generate** to auto-create a secure key) |

3. Click **Save Changes** — Render will redeploy automatically

---

## STEP 6 — Wait for deployment

1. Go to the **Logs** tab — watch the build logs
2. You'll see `Gunicorn booting` when it's live
3. Your app URL appears at the top: `https://capital-tracker-xxxx.onrender.com`

Click it — your app is live!

---

## Important notes

### Free tier sleep behaviour
Render's free tier spins down after **15 minutes of inactivity**.
- First visit after inactivity takes ~30 seconds to wake up
- After that it's fast
- To avoid this: upgrade to Starter ($7/month) or use a free uptime monitor like https://uptimerobot.com to ping it every 10 minutes

### Your data is safe
- The SQLite database lives on the persistent `/data` disk
- It survives restarts, redeployments, and sleep cycles
- The disk persists as long as your Render account exists

### Updating the app later
Whenever you change code, just run:
```bash
git add .
git commit -m "Update: description of change"
git push
```
Render auto-detects the push and redeploys in ~2 minutes.

---

## Troubleshooting

| Problem | Fix |
|---------|-----|
| Build fails | Check logs — usually a missing package in requirements.txt |
| App crashes on start | Check logs for `ModuleNotFoundError` — add missing package to requirements.txt |
| Database resets on restart | Make sure `/data` disk is mounted and `DB_DIR=/data` env var is set |
| 502 Bad Gateway | App is still starting — wait 30 seconds and refresh |
| Can't connect to GitHub | In Render, go to Account Settings → Connected Accounts → reconnect GitHub |

---

## Quick alternative: render.yaml (one-click deploy)

This repo includes a `render.yaml` file. You can use it for Blueprint deploys:
1. Render Dashboard → **New +** → **Blueprint**
2. Connect your repo — Render reads `render.yaml` and configures everything automatically



---

# UPDATE: PostgreSQL Database (Recommended — free & persistent)

SQLite on Render's free tier does NOT persist (disks require a paid plan).
PostgreSQL fixes this — Render gives a free Postgres database and your data
survives every redeploy, restart, and sleep cycle.

## Option A — Blueprint (easiest, one click)

The included render.yaml now defines both the web service AND a free Postgres
database, wired together automatically:

1. Push code to GitHub
2. Render Dashboard → New + → Blueprint
3. Select your repo → Apply
4. Done. DATABASE_URL is injected automatically.

## Option B — Manual setup

1. Render Dashboard → New + → PostgreSQL
   - Name: capital-tracker-db
   - Plan: Free
   - Click Create Database
2. Once created, copy the "Internal Database URL"
3. Go to your Web Service → Environment → Add:
   - Key: DATABASE_URL
   - Value: (paste the Internal Database URL)
4. Save — Render redeploys and the app now uses Postgres.

## How the app decides which database to use

- DATABASE_URL set  → PostgreSQL (production)
- DATABASE_URL empty → SQLite file (local development)

No code changes needed to switch — just the environment variable.

## Migrating existing SQLite data (if any)

If you already have rounds recorded in SQLite and want them in Postgres:
1. Export from the app first (Export button → JSON)
2. Set up Postgres as above
3. Re-create the plan and re-enter rounds, OR keep the JSON as your backup record

## Free tier notes

- Render free Postgres: 1 GB storage, expires after 90 days unless you
  click "Extend" in the dashboard (free, just needs a click) or upgrade.
- Set a monthly reminder to extend, or export JSON backups regularly.
