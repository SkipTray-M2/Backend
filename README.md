# SkipTrayBackend

## Branching Strategy

### Branch Hierarchy

| Branch | Purpose | Source | Merges Into |
| :--- | :--- | :--- | :--- |
| `main` | Production-ready releases | `staging`, `hotfix/*` | — |
| `staging` | Pre-production QA & integration testing | `dev`, `hotfix/*` | `main` |
| `dev` | Active integration branch for completed work | `feat/*`, `fix/*`, `chore/*` | `staging` |
| `feat/<name>` | New features (existing feature tree) | `dev` | `dev` |
| `fix/<name>` | Non-urgent bug fixes | `dev` | `dev` |
| `hotfix/<name>` | Urgent production fixes | `main` | `main`, `staging`, `dev` |

### Promotion & Merge Flow

1. **Feature / Fix -> `dev`**
   - Branch off `dev`: `git checkout -b feat/<name> dev`
   - Open a PR into `dev` and **Squash & Merge** (or merge commit) after checks and review pass.
   - Delete the `feat/*` or `fix/*` branch after merge.
2. **`dev` -> `staging`**
   - Open a PR from `dev` into `staging` when ready for QA/release candidate testing.
   - Use a **Merge Commit** to preserve release history.
3. **`staging` -> `main`**
   - After QA sign-off on `staging`, open a PR from `staging` into `main`.
   - Use a **Merge Commit** and tag the release if applicable.
4. **Hotfixes (`hotfix/<name>`)**
   - Branch off `main`: `git checkout -b hotfix/<name> main`
   - PR into `main`, then back-merge `main` into `staging` and `dev` so fixes stay in sync.

### Branch Protection Rules (Recommended on GitHub)

- Protect `main` and `staging`: require PR + at least 1 review + passing status checks; disallow force-push and direct commits.
- Protect `dev`: require PR + passing status checks; disallow force-push.

---

## Clean Architecture & Module Integration Guide

All backend modules must follow the 4-layer Clean Architecture layout already used by `domain/`, `application/`, `infrastructure/`, and `interface/v1/`.

### Layer Rules (Enforced by CI)

| Layer | Path | Allowed Dependencies | Forbidden Imports |
| :--- | :--- | :--- | :--- |
| **Domain** | `domain/<module>/` | Python stdlib, `domain/common/` | `django`, `rest_framework`, `application`, `infrastructure`, `interface` |
| **Application** | `application/<module>/` | `domain/`, `application/common/` | `django`, `rest_framework`, `infrastructure`, `interface` |
| **Infrastructure** | `infrastructure/` | `domain/`, `application/`, Django ORM, external SDKs | `interface` |
| **Interface** | `interface/v1/` | `domain/`, `application/`, `infrastructure/`, DRF | — |

### Checklist After Building a Module

1. **Wire Dependencies:** Add your repository/gateway and use-case factory to `interface/v1/container.py`.
2. **Expose Routes:** Register endpoints in `interface/v1/urls.py` (or mount a new prefix in `config/urls.py`).
3. **Register Django Settings (only if needed):**
   - If using Django-managed models/migrations, add the app to `INSTALLED_APPS` in `config/settings.py` and commit migrations (`python manage.py makemigrations`).
   - If implementing custom auth (`User`) or tenant middleware, configure `AUTH_USER_MODEL` / `MIDDLEWARE` in `config/settings.py`.
4. **Error Mapping:** Raise `DomainException` subclasses from `domain/common/exceptions.py` in `domain/` and `application/`—`interface/v1/exceptions.py` maps them to `{ error, code }` JSON responses automatically.
5. **Add Tests:** Add unit tests for `domain/` & `application/` and API tests (PostgreSQL-compatible DDL if using unmanaged tables—use `UUID`, `TIMESTAMPTZ`, `JSONB`, `BOOLEAN` on Postgres).
6. **Verify Before Opening PR:**
   ```powershell
   .\.venv\Scripts\python.exe manage.py check
   .\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
   .\.venv\Scripts\python.exe manage.py test
   ```

> **Reference:** Previous non-Clean-Architecture implementations are archived on branch `legacy/archive-modules` for domain/business-rule reference.

## Consumer Payment Checkout

- Save a checkout phone number with `PATCH /api/v1/accounts/me/` using `{"phone": "+14155550123"}`. The authenticated profile response includes the saved phone.
- Create a Zoho payment session with `POST /api/v1/payments/intents/`, an authenticated consumer token, and an `Idempotency-Key` header. The JSON body contains `canteen_id`, `pickup_slot` (an ISO timestamp or local `HH:MM`), and `items` (`menu_item_id` plus `quantity`). The sum of item quantities may not exceed five. Replays return the original session.
- Configure Zoho OAuth with `ZOHO_PAY_CLIENT_ID`, `ZOHO_PAY_CLIENT_SECRET`, `ZOHO_PAY_REFRESH_TOKEN`, and `ZOHO_PAY_ACCOUNT_ID`; the API and OAuth URLs default to Zoho India endpoints and can be overridden with `ZOHO_PAY_BASE_URL` and `ZOHO_PAY_OAUTH_URL`.
