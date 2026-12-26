## Gemini Added Memories
- `./backend` contains the FastAPI backend (`uv` package manager, Python 3.13 in CI). See `backend/AGENTS.md` for backend-specific invariants (HTML sanitization, IMAP, feed caching, Alembic/pytest).
- `./frontend` contains the Next.js + TypeScript React frontend using ShadCN components (`npm` package manager).
- **Next.js React Compiler**: `reactCompiler: true` in `frontend/next.config.ts` requires `babel-plugin-react-compiler` in `package.json` to avoid production build failures.
- **Next.js Proxy & HTTP/2 Errors**: `frontend/next.config.ts` sets `experimental.proxyTimeout: 120_000` so long-running IMAP endpoints (backfill/reprocess) do not hit the default 30s timeout. Behind HTTP/2 proxies, `Response.statusText` can be empty — always fall back to `HTTP <status>` when formatting API errors.
- **Alembic Migrations**: When adding new database models or running `alembic revision --autogenerate`, ensure models are explicitly imported in `backend/alembic/env.py` so Alembic does not generate a migration that drops tables.

## Project Management Skill

**Core Philosophy**: Prioritize maximum efficiency so the project remains completely free to run on Google Cloud Platform's free tier (`e2-micro`). Respect tight container memory budgets (`backend: 350M`, `frontend: 200M`, `watchtower: 30M` in `docker-compose.yml`) and avoid solutions that add unnecessary overhead or cost.

### 1. Running the Project
- **Local Development**: `make dev` runs Alembic migrations and starts FastAPI (`uvicorn --reload`) and Next.js (`npm run dev`) concurrently.
- **Docker Development**: `make docker-build`, `make docker-dev-up`, and `make docker-dev-down`.

### 2. Managing Dependencies
- **Backend**: `cd backend && uv add <package>` to add; `cd backend && uv sync --group test` (or `make install-backend`) to sync.
- **Frontend**: `cd frontend && npm install <package>` to add; `make install-frontend` (`npm ci`) to install.
- **Full Install**: `make install`.

### 3. Database Migrations (Backend)
- **Generate a migration**: `cd backend && uv run alembic revision --autogenerate -m "description_of_change"`.
- **Apply migrations**: `cd backend && uv run alembic upgrade head`.

### 4. Code Quality & Testing
- **Testing**: `make test` runs backend `pytest` and frontend `npm test` (Jest).
- **Linting & Type Checking**: `make lint` runs backend `ruff check .`, `ruff format --check .`, `mypy app`, and frontend `npm run lint`.
- **Frontend Build & Typecheck**: CI also runs `cd frontend && npm run typecheck` and `npm run build` — verify these before opening a PR when touching frontend code.
- Ensure all tests, linting, type checks, and builds pass before suggesting a commit.

### 5. CI/CD & Deployment Process
- **CI/CD Pipeline**: Pushing to `master`, opening a PR against `master`, publishing a release, or the weekly Monday schedule triggers `.github/workflows/ci.yml`. On `master` pushes and releases, CI builds and pushes `linux/amd64` Docker images to GHCR (`ghcr.io/samuelkaminsky/letterfeed-backend` with `GIT_SHA` baked in for `/health` version reporting, and `ghcr.io/samuelkaminsky/letterfeed-frontend`).
- **Server Deployment**: A GCP Compute Engine `e2-micro` instance uses `startup.sh` to clone the repo into `/opt/letterfeed`, fetch `.env` from Google Secret Manager (`letterfeed-env`), configure SQLite backups, and run `docker compose up -d`.
- **Continuous Deployment (Watchtower)**: `docker-compose.yml` runs `nickfedor/watchtower` (`--interval 300 --cleanup`), polling GHCR every 5 minutes to pull updated images, gracefully restart containers, and remove old images.
- **Manual Production Docker**: `make docker-up` / `make docker-down`.

### 6. Cleaning Up
- `make clean` removes generated files, caches (`.pytest_cache`, `.ruff_cache`, `__pycache__`), and dependencies (`.venv`, `node_modules`, `.next`).

## Writing Tests
- Examine existing tests first and follow established conventions.
- Pay close attention to mocks and fixtures at the top of existing test files; they show how dependencies are isolated in tests.

## Git Repo
- The default branch is `master` and is protected by a ruleset requiring PRs and passing `backend` and `frontend` CI checks (pushes to `master` auto-publish Docker images to GHCR and deploy via Watchtower).
- Develop on a feature branch and open a pull request against `master` using the `github` plugin (`gh`).
- Verify CI status (`gh pr checks`) and inspect failed logs (`gh run view --log-failed`) before finishing a PR.
- Prefer squash merges (`gh pr merge --squash --delete-branch` or `--auto --squash --delete-branch`).

## Backend

Contribute to this Python, FastAPI, and SQLAlchemy codebase using modern Python, functional patterns, and static typing:

- **Prefer Functions & Pydantic Models over Stateful Classes**: Favor pure functions for business logic and Pydantic models for request/response schemas and data validation instead of boilerplate classes with internal state.
- **Module-Based Encapsulation**: Define public APIs via module exports rather than `_`/`__` class access modifiers. Test public interfaces; if an internal helper needs direct testing, consider extracting it into its own module.
- **Strict Static Typing**: Add type hints to all function signatures, avoid `Any`, and validate API inputs/outputs with Pydantic.
- **Idiomatic Python Data Structures**: Prefer list comprehensions/generator expressions over imperative `for` loops when building collections, and pick the right built-in type (`list`, `tuple`, `set`, `dict`).
- **FastAPI, SQLAlchemy & Alembic**:
  - Use FastAPI dependency injection for per-request database sessions and shared resources.
  - Use `async`/`await` for I/O-bound work and run independent I/O concurrently where appropriate.
  - Use the SQLAlchemy ORM (avoid raw SQL), prevent N+1 queries with `joinedload`/`selectinload`, and keep external side effects isolated from core logic.
  - Pair every schema change with a clear, reversible Alembic migration.

## Frontend

Prioritize plain JavaScript objects with TypeScript `interface` or `type` declarations over JavaScript classes:

- **Plain Objects over Classes**: Plain objects integrate cleanly with React props/state, avoid constructor/`this` boilerplate, encourage immutability, and serialize cleanly to JSON.
- **ES Module Encapsulation**: Export only the public API; keep helpers unexported. Needing to spy on or stub unexported internals in tests is a code smell — extract into a dedicated module instead.
- **No `any`; Prefer `unknown` & Minimal Assertions**: Avoid `any`. Use `unknown` with explicit narrowing (`typeof`, `instanceof`, type guards) for untyped values. Use `as Type` assertions sparingly (never to poke at private internals in tests).
- **Declarative Array Operators**: Prefer immutable array methods (`.map()`, `.filter()`, `.reduce()`, `.slice()`, `.sort()`) over imperative `for` loops.

## React Guidelines

Follow these rules in all React code:

- **Functional Components & Hooks Only**: Manage state with `useState`/`useReducer` and external synchronization with `useEffect`; never write class components. Follow the Rules of Hooks (call Hooks unconditionally at the top level of components or custom Hooks).
- **Pure Renders & One-Way Data Flow**: Keep render bodies free of side effects (subscriptions, fetches, external mutations). Pass data down via props; lift shared state or use Context rather than syncing local state.
- **Immutable State Updates**: Never mutate state objects/arrays in place; pass new copies (or functional updates `setState(prev => ...)`) to state setters.
- **Use `useEffect` Sparingly**: Only use `useEffect` to synchronize with external systems — never for user-triggered actions (use event handlers) or "do X when Y changes" logic. Do not call `setState` synchronously inside `useEffect`. Include exhaustive dependencies (never suppress ESLint deps rules) and return cleanup functions when subscribing to resources.
- **Minimal `useRef`**: Only use refs for DOM focus, animations, or non-React libraries — never for reactive UI state, and never read/write `ref.current` during render.
- **Composition & Concurrency**: Break UI into small, reusable components and custom Hooks. Write components to remain correct under Strict Mode double-renders and concurrent scheduling.
- **Avoid Network Waterfalls**: Start independent fetches in parallel, leverage Suspense/Server Components where appropriate, and avoid redundant requests.
- **Rely on React Compiler**: Omit manual `useMemo`, `useCallback`, and `React.memo` unless clearly required; write clean, side-effect-free components so the React Compiler can optimize them.
- **Non-Blocking UX**: Prefer lightweight skeletons/placeholders over intrusive spinners, handle errors cleanly with inline states or error boundaries, and render partial data when available.

## Comments Policy
- Only write high-value comments if at all. Avoid talking to the user through comments.
