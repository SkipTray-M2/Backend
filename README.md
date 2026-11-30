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
