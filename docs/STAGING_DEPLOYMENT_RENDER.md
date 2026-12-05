# SkipTray v2 Backend — Render Staging Deployment Guide

> **Target Platform:** Render Web Service (Free Tier — `0.1 CPU`, `512 MB RAM`)  
> **Database:** Supabase PostgreSQL (Transaction Pooler, Port `6543`)  
> **WSGI Entrypoint:** `config.wsgi:application`  
> **Health Endpoint:** `GET /api/v1/health/`  

---

## Contents

1. [Architecture & Free-Tier Constraints](#1-architecture--free-tier-constraints)
2. [Prerequisites](#2-prerequisites)
3. [Render Web Service Setup](#3-render-web-service-setup)
4. [Environment Variables](#4-environment-variables)
5. [Post-Deploy Smoke Tests](#5-post-deploy-smoke-tests)
6. [Client Wiring (Vite & Expo)](#6-client-wiring-vite--expo)
7. [Cold-Start Behavior & QA Checklist](#7-cold-start-behavior--qa-checklist)

---

## 1. Architecture & Free-Tier Constraints

```text
  Vite Web Apps / Expo App
             │
             │  HTTPS + x-tenant-slug
             ▼
  Render Reverse Proxy (TLS termination)
             │
             │  HTTP_X_FORWARDED_PROTO=https
             ▼
  Gunicorn (1 worker, 4 threads, 512 MB cap)
     ├── WhiteNoiseMiddleware ──▶ staticfiles/ (Admin & DRF assets)
     └── Django REST Framework ─▶ Supabase Transaction Pooler (:6543)
```

To run reliably within Render's **512 MB RAM** limit and **15-minute idle sleep cycle**:
- **Single Gunicorn Worker:** `--workers 1 --threads 4 --max-requests 1000 --max-requests-jitter 50` prevents out-of-memory (`OOMKilled`) crashes while recycling memory periodically.
- **Zero Persistent DB Connections:** `DB_CONN_MAX_AGE=0` and `DISABLE_SERVER_SIDE_CURSORS=True` prevent connection exhaustion on Supabase's PgBouncer pooler.
- **Self-Contained Static Assets:** `WhiteNoiseMiddleware` serves Django Admin and DRF static files directly from `staticfiles/`.

---

## 2. Prerequisites

Before creating the Render service, confirm the following:

- [ ] **Target Branch:** Your latest backend code is pushed to `staging` (or `dev`).
- [ ] **Supabase Transaction Pooler URI (Port `6543`):**
  1. Open your **Supabase Project Dashboard**.
  2. Click **Connect** in the top bar (or go to **Project Settings → Database → Connection string**).
  3. Select **Method: Transaction pooler** (host `aws-0-<region>.pooler.supabase.com`, port **`6543`**).
  4. Copy the URI:
     ```text
     postgresql://postgres.<project-ref>:[YOUR-PASSWORD]@aws-0-ap-south-1.pooler.supabase.com:6543/postgres
     ```

> **Important:** Do **not** use the Direct Connection (`:5432`) or Session Pooler (`:5432`) URLs for the Render Free tier. Only the **Transaction Pooler (`:6543`)** is safe across frequent sleep/wake cycles.

---

## 3. Render Web Service Setup

Deploy either via **Blueprint** (auto-detected from [`render.yaml`](../render.yaml)) or manually via **New → Web Service** in the Render Dashboard using these exact values:

| Setting | Value | Notes |
| :--- | :--- | :--- |
| **Root Directory** | *(blank)* | Repository root |
| **Branch** | `staging` | Or `dev` for pre-staging testing |
| **Runtime** | `Python 3` | — |
| **Build Command** | `bash build.sh` | Installs deps, runs `collectstatic`, runs `migrate` |
| **Start Command** | `gunicorn config.wsgi:application --workers 1 --threads 4 --max-requests 1000 --max-requests-jitter 50 --timeout 60 --bind 0.0.0.0:$PORT` | Tuned for 512 MB RAM cap |
| **Health Check Path** | `/api/v1/health/` | Returns `200 OK` `{"status": "ok"}` |
| **Instance Type** | `Free` | `0.1 CPU`, `512 MB RAM` |

---

## 4. Environment Variables

Configure these variables in **Render Dashboard → Environment** (or fill in the `sync: false` prompts when deploying via `render.yaml`).

### 4.1 Core & Security

| Variable | Secret | Example / Recommended Value | Source / Purpose |
| :--- | :---: | :--- | :--- |
| `DEBUG` | No | `False` | Enables HSTS, SSL redirect, and `SECURE_PROXY_SSL_HEADER`. |
| `SECRET_KEY` | **Yes** | *(50+ random chars)* | Render `generateValue` or `python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"` |
| `ALLOWED_HOSTS` | No | `localhost,127.0.0.1` | Comma-separated extra hosts. `RENDER_EXTERNAL_HOSTNAME` (`*.onrender.com`) is added automatically. |
| `CSRF_TRUSTED_ORIGINS` | No | `https://staging-admin.skiptray.com` | Comma-separated HTTPS origins for Django Admin. `https://$RENDER_EXTERNAL_HOSTNAME` is added automatically. |
| `CORS_ALLOWED_ORIGINS` | No | `https://staging.skiptray.com,http://localhost:5173,http://localhost:8081` | Comma-separated Vite/Expo web origins. `https://*.skiptray.com` is already allowed by regex. |
| `NUM_PROXIES` | No | `1` | Required so DRF IP throttling reads `X-Forwarded-For` behind Render's proxy. |

### 4.2 Database & Supabase

| Variable | Secret | Example / Recommended Value | Source / Purpose |
| :--- | :---: | :--- | :--- |
| `DATABASE_URL` | **Yes** | `postgresql://postgres.<ref>:<pw>@aws-0-<region>.pooler.supabase.com:6543/postgres` | Supabase **Connect → Transaction pooler (port `6543`)**. |
| `DB_CONN_MAX_AGE` | No | `0` | Must be `0` for PgBouncer transaction pooling. |
| `SUPABASE_URL` | No | `https://<project-ref>.supabase.co` | Supabase **Project Settings → API → Project URL**. |
| `SUPABASE_SERVICE_ROLE_KEY` | **Yes** | `eyJhbGciOi...` | Supabase **Project Settings → API → `service_role` secret**. |
| `SUPABASE_JWT_SECRET` | **Yes** | `<jwt-secret>` | Supabase **Project Settings → API → JWT Settings → JWT Secret**. |

### 4.3 Payments & OTP

| Variable | Secret | Example / Recommended Value | Source / Purpose |
| :--- | :---: | :--- | :--- |
| `PAYMENT_WEBHOOK_SECRET` | **Yes** | `<zoho-pay-webhook-secret>` | Payment gateway dashboard (required when `DEBUG=False`). |
| `OTP_HMAC_SECRET` | **Yes** | `<64-char-hex-secret>` | Generate via `python -c "import secrets; print(secrets.token_hex(32))"` |

---

## 5. Post-Deploy Smoke Tests

Once Render marks the deploy **Live**, run the checks below (replacing `<RENDER_URL>` with your service URL, e.g. `https://skiptray-backend-staging.onrender.com`).

### 5.1 Health Check

```bash
curl -i <RENDER_URL>/api/v1/health/
```

**Expected:**
- Status: `HTTP/1.1 200 OK`
- Body: `{"status": "ok"}`

### 5.2 CORS Preflight (with `x-tenant-slug`)

```bash
curl -i -X OPTIONS <RENDER_URL>/api/v1/health/ \
  -H "Origin: https://staging.skiptray.com" \
  -H "Access-Control-Request-Method: GET" \
  -H "Access-Control-Request-Headers: authorization,content-type,x-tenant-slug"
```

**Expected:**
- Status: `HTTP/1.1 200 OK`
- `Access-Control-Allow-Origin: https://staging.skiptray.com`
- `Access-Control-Allow-Headers` includes `x-tenant-slug`

### 5.3 Authenticated Route (`/api/v1/accounts/me/`)

Verify fail-closed auth without a token:

```bash
curl -i <RENDER_URL>/api/v1/accounts/me/
```

**Expected:** `HTTP/1.1 401 Unauthorized`

Verify with a valid Bearer token and tenant slug:

```bash
curl -i <RENDER_URL>/api/v1/accounts/me/ \
  -H "Authorization: Bearer <ACCESS_TOKEN>" \
  -H "x-tenant-slug: <TENANT_SLUG>"
```

**Expected:** `HTTP/1.1 200 OK` with the authenticated account payload.

---

## 6. Client Wiring (Vite & Expo)

Point your staging frontend builds to the Render URL:

| Client | Env Variable | Value |
| :--- | :--- | :--- |
| **Vite Web Apps** *(Consumer, Kitchen, Uni Admin, Super Admin)* | `VITE_API_BASE_URL` | `https://skiptray-backend-staging.onrender.com/api/v1` |
| **Expo Mobile App** | `EXPO_PUBLIC_API_BASE_URL` | `https://skiptray-backend-staging.onrender.com/api/v1` |

> **Tip:** Make sure every deployed Vite staging domain is listed in `CORS_ALLOWED_ORIGINS` (or hosted under `https://*.skiptray.com`). If testing Expo Web locally against staging, include `http://localhost:8081` in `CORS_ALLOWED_ORIGINS`.

---

## 7. Cold-Start Behavior & QA Checklist

- **Idle Spin-Down:** Render's Free tier spins down after **15 minutes of inactivity**.
- **Cold-Start Latency:** The first request after spin-down takes **30–50 seconds** while the container boots and Gunicorn starts.
- **Pre-QA Warmup:** Before starting manual or automated QA sessions, wake the instance first:
  ```bash
  curl -s <RENDER_URL>/api/v1/health/
  ```
  Wait for `{"status": "ok"}` before running client flows so initial requests do not hit client-side timeouts.
