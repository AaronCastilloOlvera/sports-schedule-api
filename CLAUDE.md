# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Activate virtual environment (Windows)
venv\Scripts\activate.bat

# Install dependencies
pip install -r requirements.txt

# Run the FastAPI server (dev)
uvicorn main:app --reload

# Run the background orchestrator (separate process)
python orchestrator.py

# Database migrations
alembic revision --autogenerate -m "description of change"
alembic upgrade head
```

The `Procfile` starts only the web server. The orchestrator must be started as a **separate process** — it is never managed by the FastAPI app.

## Architecture

Two independent entry points:
- `main.py` — FastAPI app. Registers all routers and creates DB tables on startup via `models.Base.metadata.create_all()`.
- `orchestrator.py` — APScheduler `AsyncIOScheduler`. Manages all background jobs with `max_instances=1` to prevent overlapping runs.

### Request flow

Routes are thin HTTP contracts. All business logic lives in `services/`:

```
Route → Service → DB query (historical data)
Route → Service → Redis (live/today's schedule, odds)
```

**Auth** — single-admin JWT (`utils/auth.py`, `routes/auth.py`). `POST /auth/login` is the only public router; every other router is registered in `main.py` with `dependencies=[Depends(require_admin)]`, so a new router is protected by default. `/` and `/health` (defined on the app, not a router) stay public for Railway health checks. Credentials come from env vars (no users table) and the module **fails closed**: missing `ADMIN_USERNAME`/`ADMIN_PASSWORD_HASH`/`JWT_SECRET` → login 503 and every protected route 401. Failed logins are rate-limited in memory per client IP (5 per 15 min; IP taken from the last `X-Forwarded-For` hop because Railway's proxy fronts every request). Swagger (`/docs`, `/redoc`, `/openapi.json`) only exists when `APP_ENV=localhost`. The orchestrator writes to the DB directly and never calls the API, so it's unaffected.

`routes/dev_tools.py` endpoints are **localhost-only** — they must not be exposed in production. Current endpoints: `POST /dev-tools/sync-db`, `POST /dev-tools/persist-fixtures?date=YYYY-MM-DD`.

`routes/bankroll.py` — CRUD for deposit/withdrawal transactions. Endpoints: `GET /bankroll/transactions`, `POST /bankroll/transactions`, `PUT /bankroll/transactions/{id}`, `DELETE /bankroll/transactions/{id}`. Business logic in `services/bankroll_service.py`. Model in `models/bankroll_transaction.py`.

`routes/bets.py` — Betting ticket CRUD. Endpoints: `GET /bets/get-tickets`, `GET /bets/stats`, `GET /bets/analytics`, `GET /bets/leagues?sport=X` (distinct league values from DB per sport, used for autocomplete), `GET /bets/get-ticket-by-id`, `POST /bets/create-ticket`, `PUT /bets/update-ticket`, `DELETE /bets/delete-ticket`, `POST /bets/upload-ticket-image`. Business logic in `services/bet_service.py`.

`routes/playdoit.py` — Playdoit (Altenar) ticket import. **The browser talks to Playdoit, never this server**: Cloudflare in front of Playdoit's API returns a 403 HTML block page to datacenter IPs like Railway's, while the user's own connection works with the same token. Flow: the frontend fetches the bet history (`src/api/playdoit.js`) → `POST /playdoit/pending {bet_ids}` returns the ids that still need their detail (new or not yet final) → the frontend fetches those details with a 1s courtesy pause between calls → `POST /playdoit/import {bets, dry_run}` maps and saves them (`services/playdoit_import_service.py`). The Playdoit session token never reaches the backend. Don't move the fetching back server-side, and don't try to disguise server requests as a browser to get past Cloudflare.

`utils/odds.py` — Shared `normalize_odds(val)` utility. Detects American odds (abs ≥ 100 and whole number) and converts to decimal; decimal odds pass through unchanged. Imported by the MLB/NFL/NBA radars and the Playdoit import. Never duplicate this logic elsewhere.

`routes/mlb_radar.py` — MLB Radar: motor de picks de béisbol. **MLB only — LMB fue retirado por completo** (ESPN no tiene cobertura de LMB; verificado: `.../baseball/lmb/scoreboard` y `.../mexican-league/scoreboard` devuelven 400). Endpoints: `GET /mlb-radar/suggestions?date=`, `GET /mlb-radar/cached?date=`, `GET /mlb-radar/accuracy?days=&min_confidence=&date=`. Lógica en `services/mlb_radar_service.py`, worker nocturno en `tasks/prewarm_mlb_radar.py`. **Redis-only, sin tablas ni migraciones** — `site.api.espn.com`/`site.web.api.espn.com` son gratuitas y sin cuota, así que re-consultar historia no cuesta nada. Cuatro mercados: `moneyline`, `nrfi`, `total` (líneas fijas 7.5/8.5/9.5), `hits` (líneas fijas 14.5–18.5, hits combinados del juego). Las líneas de `total` y `hits` se eligen por cercanía a la expectativa neutral, **nunca** desde la proyección propia — elegirla desde la proyección garantiza caer del lado cómodo y produce hit rates ficticios. La expectativa neutral de `total`/`hits` también se ajusta por día de la semana y franja horaria (`compute_day_time_multipliers()`, espejo de `_compute_dow_multipliers()` de fútbol): un multiplicador por día específico (0=Lun..6=Dom, sin categoría aparte de entre-semana/fin-de-semana — el efecto de fin de semana ya lo capturan sáb/dom) y otro por franja horaria LOCAL del estadio (`day` <15:00, `afternoon` 15:00–18:00, `evening` 18:00+), gateados por `DOW_MIN_SAMPLE` igual que park factor. La hora local resuelve las 4 zonas horarias de EEUU vía `MLBApiClient.get_team_timezone()` — **tabla estática** de las 30 franquicias (ESPN no expone tz/coordenadas de venue), no una llamada de red cacheada. Nunca se aplica a `moneyline`/`nrfi` (mercados de probabilidad, no de valor proyectado vs línea). Confianza topada por tamaño de muestra (`CONFIDENCE_CAPS`); nunca emite 100. `moneyline` y `total` llevan el momio DECIMAL real de DraftKings (`pickcenter`, vía `utils/odds.py:normalize_odds`) cuando está disponible — para `total` solo si la línea real de DK coincide con la línea fija que elegimos, si no `odd: None` para no mentir el payout. `nrfi` y `hits` no tienen mercado DraftKings equivalente y siempre llevan `odd: None`. `get_accuracy()` reporta `roi` real (staked/returned) igual que NFL Radar, además del hit rate por mercado/banda de confianza que ya tenía.

**Pick grading (all radars)** — every radar exposes `GET /{bet,mlb,nfl,nba}-radar/results?date=` with the same shape: `{game_id: {status, final, score, clock/elapsed, picks: [{market, side, line, state, actual, margin}]}}`, `state` ∈ won/lost/push/winning/losing/even/pending/void/unknown. Soccer reads `bet_radar:results:{date}` (written by `LiveWorker` every tick, see Redis table); NFL/NBA/MLB grade on read against their 2-min schedule cache (ESPN, no quota). Settlement logic lives in exactly one place per family — `bet_radar_service.settle_pick` (soccer) and `services/radar_settlement.py:settle_game_pick` (NFL/NBA/MLB) — and each radar's `_evaluate_pick` (accuracy) goes through the same function, so live ✓/✗ and accuracy can never disagree.

`routes/baseball.py` — Baseball schedule and boxscore endpoints. **MLB only.** Endpoints: `GET /baseball/schedule?date=YYYY-MM-DD`, `GET /baseball/boxscore/{game_pk}` (ESPN event id), `GET /baseball/pitcher-stats/{person_id}`, `GET /baseball/pitcher-gamelog/{person_id}?seasons=`, `GET /baseball/games-scores?game_pks=`. Business logic in `services/baseball_service.py`. Data from `services/mlb_api_client.py` → ESPN's unofficial `site.api.espn.com/apis/site/v2/sports/baseball/mlb` (scoreboard/summary) and `site.web.api.espn.com/apis/common/v3/sports/baseball/mlb` (pitcher gamelog, different host). Every method returns ESPN's native response shape untouched — zero translation back to the old MLB Stats API format. Redis cache TTL: 2 min for schedule/boxscore.

`routes/nfl_radar.py` — NFL Radar: motor de picks de fútbol americano contra la línea de DraftKings. Endpoints: `GET /nfl-radar/suggestions?date=`, `GET /nfl-radar/cached?date=`, `GET /nfl-radar/accuracy?days=&min_confidence=&date=`. Lógica en `services/nfl_radar_service.py`, worker nocturno en `tasks/prewarm_nfl_radar.py`. **Redis-only, sin tablas ni migraciones.** Fuente: `site.api.espn.com/apis/site/v2/sports/football/nfl` — API no oficial de ESPN, gratuita y sin auth, pero indocumentada (`time.sleep(0.3)` entre llamadas secuenciales, nunca golpearla de más). A diferencia de MLB (sin momios) y de BetRadar de fútbol (momios parciales), aquí **sí hay momios reales** de casa de apuestas (`pickcenter`, se prefiere DraftKings). El motor no elige línea — la pone DraftKings — solo estima si la probabilidad implícita del mercado está mal: `edge = nuestra_prob − prob_implícita_del_mercado` (devig de dos vías estándar). Tres mercados, los tres con momio real: `moneyline`, `spread` (hándicap), `total`. Confianza topada por tamaño de muestra (`CONFIDENCE_CAPS`, idéntico a MLB) y gateada por `MIN_EDGE` (2pp) — nunca emite 100. `odd` lleva el momio DECIMAL real del lado recomendado (vía `utils/odds.py:normalize_odds`), a diferencia de MLB donde siempre es `None`. `HOME_FIELD_ADV`, `MARGIN_STD` y `TOTAL_STD` están derivados de la temporada regular 2025 completa (ver comentarios en el servicio), no son valores de libro de texto. **Importante:** el endpoint ESPN ignora `year` cuando se combina con `week` — la temporada se selecciona con `dates=<year>`, no `year=<year>`; `services/nfl_api_client.py` esconde esta rareza detrás de un parámetro `year` normal. `get_day()` retries the live scoreboard call (`SCOREBOARD_RETRIES=3`) and falls back to the existing cache instead of overwriting it with "no games" if ESPN still returns 0 events.

### Background job chain

All times are `America/Mexico_City`. The same workers run in two places:

- **AWS (live)** — `lambda_jobs.py` runs one task per invocation (`{"task": "..."}`), reusing the API zip. EventBridge Scheduler sends `live_update` every 5 min; the nightly pipeline is the Step Functions state machine in `infra/main/jobs.tf`, one Lambda invocation per step so each gets its own 15-minute limit. A failed step doesn't stop the next. `jobs_enabled` in `infra/main/variables.tf` turns both schedules on or off.
- **Railway (off, kept as fallback)** — `orchestrator.py`, an APScheduler process that runs the same pipeline sequentially via `await asyncio.to_thread()`. Never run it while the AWS schedules are on, or API-Sports quota and Telegram messages double.

```
00:15  nightly pipeline

         Phase 1 — Redis / prep
         ├── prewarm_match_schedules()   →  matches:date:{YYYY-MM-DD}
         │   (AWS runs everything below in parallel; it only needs step 1)
         ├── calculate_live_windows()    →  live:windows:{YYYY-MM-DD}
         ├── prewarm_odds()              →  odds:{fixture_id}
         │   └── prewarm_scout()         →  bet_radar:{YYYY-MM-DD}        (reads the odds)
         ├── prewarm_mlb_radar()         →  mlb_radar:{YYYY-MM-DD}
         ├── prewarm_nfl_radar()         →  nfl_radar:{YYYY-MM-DD}
         └── prewarm_nba_radar()         →  nba_radar:{YYYY-MM-DD}        (ESPN radars: no-op on nights with no games)

         Phase 2 — DB persist, skipped with a Telegram warning when API-Sports has < 500 calls left
         ├── persist_finished_fixtures() →  finished fixtures of the last 3 days (API → BD)
         ├── persist_recent_matches()    →  last 5 per team playing in the next 2 days
         └── persist_h2h_fixtures()      →  H2H history of those pairs

∞      run_live_update()                (every WORKER_INTERVAL_MINUTES, default 5)
```

Persist workers run one after another, never in parallel, to keep the 0.6 s pause between API-Sports calls. On Lambda they get a deadline 2 min before the hard limit and stop **between** fixtures; a fixture is written in one commit only after its four detail calls succeed, so a cut never leaves one half-saved, and the next run picks up what's left. Finished fixtures look back 3 days for that reason.

The live worker keeps its state in Redis (`live:windows:{date}`, `live:games_pending`, `live:tracking_ids`), so it survives restarts and works on Lambda, where each invocation can be a fresh process. If today's windows are missing, the next tick computes them from the cached schedule. Yesterday's windows are read too, so a late kickoff that runs past midnight stays covered.

`run_live_update` skips the API call if the current UTC time is outside every active window **and** `active_games_pending` is `False`.

### Two data sources — why both exist

**Redis** holds ephemeral data that changes frequently or needs sub-millisecond access under high concurrency. Keys expire automatically; losing Redis degrades the API but never loses permanent data.

**PostgreSQL** holds all permanent data — both for ML training and for serving API endpoints. Historical fixture data (H2H, recent matches) is read directly from the DB by live endpoints.

| Data | Where | Why |
|---|---|---|
| Live match data | Redis only | Written every 5 min by `run_live_update`, read by every frontend poll simultaneously — high read/write frequency makes DB a bottleneck |
| Today's match schedules, odds | Redis only | Ephemeral — change frequently and don't need permanent storage |
| H2H history, recent match history | DB only | Persisted nightly; served by `/matches/headtohead` and `/teams/{id}/recent-matches` with full stats from `fixture_team_stats` |
| Finished fixture details (events, lineups, player stats) | DB only | Static after match ends; used for ML training and future analytics endpoints |
| League registry, betting tickets | DB only | User data — must be permanent |

### Redis

`get_redis_connection()` returns a `(client, error)` tuple — `client` may be `None`. Every caller must handle this gracefully; Redis is non-critical (the API returns `207 Degraded` when Redis is down but DB is healthy).

**Cache key ownership** (no two services write to the same pattern):

| Key pattern | TTL | Owner |
|---|---|---|
| `matches:date:{YYYY-MM-DD}` | 5 days | `MatchService` |
| `odds:{fixture_id}` | 12 h | `OddsService` |
| `bet_radar:results:{YYYY-MM-DD}` | 30 d | `LiveWorker` — per-fixture pick grading (won/lost/winning/losing/pending/void + margin), refreshed every tick via batched `/fixtures?ids=` (≤20 per call); provisional, the nightly DB persist is definitive |
| `live:windows:{YYYY-MM-DD}` | 2 d | `LiveWorker` — merged kickoff windows for that MX day |
| `live:games_pending` / `live:tracking_ids` | 1 h / 10 min | `LiveWorker` |
| `mlb:day:{date}` | 30 d | `MLBRadarService` |
| `mlb:gamelog:{pitcher_id}:{season}` | 12 h | `MLBRadarService` |
| `mlb:pitcher:{pitcher_id}:{date}` | 2 d | `MLBRadarService` |
| `mlb_radar:{date}` | 30 d | `MLBRadarPrewarmWorker` |
| `mlb_radar:accuracy:{end}:{days}:{min_conf}` | 1 h | `MLBRadarService` |
| `nfl:day:{YYYY-MM-DD}` | 30 d | `NFLRadarService` |
| `nfl_radar:{YYYY-MM-DD}` | 30 d | `NFLRadarPrewarmWorker` |
| `nfl_radar:accuracy:{end}:{days}:{min_conf}` | 1 h | `NFLRadarService` |

Match data is **never written to the database** — it lives exclusively in Redis.

### Database

PostgreSQL holds all permanent data. Sessions are injected via `Depends(get_db)` in routes; background workers create `SessionLocal()` inside each job and close it in a `finally` block — sessions are never stored on the class instance.

#### Core tables
- `leagues` — favorite league registry
- `countries` — country reference data
- `betting_tickets` — user betting history
- `bankroll_transactions` — deposit/withdrawal history for bankroll tracking (see `models/bankroll_transaction.py`)

#### Fixture persistence tables (for ML, sports analytics, and API serving)

Populated nightly by the persist pipeline. The `fixtures.id` is the API-Sports fixture ID (no autoincrement) — makes every insert idempotent. H2H and recent-match endpoints read directly from these tables.

| Table | Rows per fixture | Purpose |
|---|---|---|
| `fixtures` | 1 | Match result, score, metadata |
| `fixture_team_stats` | 2 (one per team) | Shots, possession, xG, corners, cards — primary ML features |
| `fixture_events` | N | Goal/card/sub timeline — goal timing, momentum analysis |
| `fixture_lineups` | ~22 starters + subs | Formation, starting XI — detect key player absences |
| `fixture_player_stats` | ~22–26 | Individual ratings, goals, passes, tackles |

**Persist pipeline flow (Phase 2 — tres workers, todos API → BD directo):**

Cada worker checa `db.query(Fixture).filter(Fixture.id == fixture_id).first()` antes de hacer cualquier llamada de detalle — si el fixture ya está en BD, se salta por completo.

**Filtro de partidos juveniles** — los tres workers aplican `is_youth_match()` de `tasks/filters.py` antes de procesar. Solo filtra la liga Friendlies (ID 10) cuando algún equipo contiene patrón de categoría juvenil (U17, U21, Under-21, etc.). Otras ligas no se filtran.

| Worker | Llamadas de lista | Llamadas de detalle | Total por fixture |
|---|---|---|---|
| `persist_recent_matches` | 1 por equipo | 4 por fixture nuevo | 4 |
| `persist_h2h_fixtures` | 1 por par de equipos | 4 por fixture nuevo | 4 |
| `persist_finished_fixtures` | 0 (ya tiene la lista del schedule) | 4 por fixture nuevo | 4 |

**Costo aproximado asumiendo ~20 partidos/día y ~40 equipos únicos:**

*Noche 1 (BD vacía):*
- `persist_recent_matches`: 40 llamadas de lista + 40 equipos × 5 fixtures × 4 detalles = **840 calls**
- `persist_h2h_fixtures`: 20 llamadas de lista + 20 pares × 10 fixtures × 4 detalles = **820 calls**
- `persist_finished_fixtures`: 20 fixtures × 4 detalles = **80 calls**
- **Total noche 1: ~1,740 calls**

*Noches siguientes (BD ya poblada):*
- `persist_recent_matches`: 40 llamadas de lista + solo fixtures nuevos (~1 por equipo) × 4 = **200 calls**
- `persist_h2h_fixtures`: 20 llamadas de lista + solo el nuevo H2H por par × 4 = **100 calls**
- `persist_finished_fixtures`: 20 fixtures × 4 = **80 calls**
- **Total noche steady-state: ~380 calls**

El costo se autooptimiza — a medida que la BD se llena, las llamadas de detalle se eliminan. Solo se pagan listas (inevitables) + fixtures genuinamente nuevos. Con un límite de 7,500 calls/día, el pipeline nocturno ocupa ~5% del cupo en estado estable.

## Environment variables

| Variable | Default | Owner | Description |
|---|---|---|---|
| `DATABASE_URL` | — | DB | PostgreSQL connection string (required) |
| `REDIS_URL` | — | Redis | Full Redis URL; if absent, falls back to host/port/db below |
| `REDIS_HOST` | `localhost` | Redis | Redis host (used when `REDIS_URL` is not set) |
| `REDIS_PORT` | `6379` | Redis | Redis port |
| `REDIS_DB` | `0` | Redis | Redis logical DB index |
| `API_URL` | — | API-Sports | RapidAPI host for API-Sports (e.g. `v3.football.api-sports.io`) |
| `API_KEY` | — | API-Sports | RapidAPI key |
| `TELEGRAM_BOT_TOKEN` | — | Notifications | Telegram bot token for pipeline status messages |
| `TELEGRAM_CHAT_ID` | — | Notifications | Telegram chat/channel ID to receive messages |
| `ALLOWED_ORIGINS` | `""` | CORS | Comma-separated list of allowed CORS origins |
| `APP_ENV` | — | Dev tools | Set to `localhost` to enable dev-tools endpoints and Swagger `/docs` |
| `ADMIN_USERNAME` | — | Auth | The single admin's username (required — API is closed without it) |
| `ADMIN_PASSWORD_HASH` | — | Auth | bcrypt hash of the admin password, never the plain password. In a local `.env`, wrap it in single quotes (it contains `$`) |
| `JWT_SECRET` | — | Auth | Random secret that signs session tokens (required). Rotating it signs everyone out |
| `JWT_EXPIRE_HOURS` | `24` | Auth | Session lifetime |
| `PIPELINE_HOUR` | `0` | Orchestrator | Hour (MX time) when the nightly pipeline cron fires |
| `PIPELINE_MINUTE` | `15` | Orchestrator | Minute when the nightly pipeline cron fires |
| `WORKER_INTERVAL_MINUTES` | `5` | Orchestrator | How often `run_live_update` runs |
| `DAYS_TO_PREWARM` | `5` | `prewarm_h2h` | Days ahead to fetch and cache match schedules |
| `RECENT_MATCHES_DAYS` | `2` | `persist_recent_matches` | Days ahead to collect team IDs for last-5 recent matches |
| `H2H_DAYS` | `2` | `persist_h2h_fixtures` | Days ahead to collect team pairs for H2H history |
| `PG_DUMP_PATH` | — | Dev tools | Path to `pg_dump` binary (localhost DB sync only) |
| `PSQL_PATH` | — | Dev tools | Path to `psql` binary (localhost DB sync only) |
| `RAILWAY_DB_URL` | — | Dev tools | Source DB URL for localhost DB sync |
## Development rules

**Rate limiting** — place `time.sleep(0.6)` before every sequential, uncached call to API-Sports. Cached responses never trigger a sleep.

**Telegram notifications** — every background task sends exactly one success notification via `NotificationService.send_message()` on completion. No payload data; just a status line with the sport after the status icon (⚽ football, ⚾ MLB, 🏈 NFL, 🏀 NBA), e.g. `✅ ⚽ Task Executed: H2H Data Cached`. Errors go to stdout only.

**Timezone convention** — user-facing date logic (determining "today") uses `America/Mexico_City`. Internal timestamps and window comparisons use UTC.

**Odds filtering** — `OddsService` only stores bet365, 1xBet, and Betano bookmakers. Defined in `ALLOWED_BOOKMAKERS` constant in `services/odds_service.py`.

**Alembic** — `migrations/env.py` imports `Base` from `models.base` and imports the `models` package so all models register for autogenerate detection. When adding a new model: create the file, import it in `models/__init__.py`, then run `alembic revision --autogenerate`.

**Memory — persist workers** — call `db.expunge_all()` after every `db.commit()` inside persist loops. SQLAlchemy's identity map holds references to every committed object until the session closes; without this, processing 100+ fixtures accumulates thousands of ORM objects in RAM.

## Future plans / Next features

### Feature: Historical fixture backfill worker

Worker on-demand que persiste fixtures históricos hacia atrás para alimentar el dataset de entrenamiento de `ml/predict_tomorrow.py`. El modelo necesita ~500-1,000 partidos para producir predicciones con señal real; sin este worker solo tiene los partidos que el pipeline nocturno ha acumulado desde que arrancó.

**Input:** una fecha (`YYYY-MM-DD`). El worker procesa todos los partidos terminados de ese día y los persiste en la BD. Para cubrir semanas o meses se llama múltiples veces, un día a la vez, yendo hacia atrás.

**Flujo por ejecución:**
1. Consultar presupuesto de API disponible (`SportsAPIClient.get_api_status()` → `requests_remaining`). Calcular cuántos fixtures puede procesar: `budget = (remaining - SAFETY_MARGIN) // CALLS_PER_FIXTURE`.
2. Llamar `GET /fixtures?date={date}` → lista de fixtures del día.
3. Filtrar los que ya existen en la tabla `fixtures` (idempotente — re-ejecutar el mismo día no hace nada).
4. Tomar los primeros `min(pendientes, budget)` fixtures.
5. Por cada fixture: fetch statistics + events + lineups + player_stats (3 llamadas, `time.sleep(0.6)` entre cada una). Persistir con la misma lógica de `PersistFinishedFixturesWorker._build_*`.
6. Retornar un resumen: `{date, persisted, skipped, api_calls_used, budget_remaining}`.

**Constantes clave:**
```python
CALLS_PER_FIXTURE = 3   # statistics + events + lineups (player_stats opcional)
SAFETY_MARGIN     = 500 # llamadas reservadas para el pipeline nocturno normal
```

**Cálculo de capacidad:** Con 7,500 llamadas/día y ~380 de consumo base del pipeline en estado estable, quedan ~7,100 disponibles. A 3 llamadas/fixture: ~1,800 fixtures/día máximo. Un día promedio tiene 15-30 partidos → el worker puede procesar ~60-180 días de historial por día de quota disponible. En la práctica, correr 1-2 veces al día procesando fechas distintas cada vez.

**Trigger:** endpoint dev-tools `POST /dev-tools/backfill?date=YYYY-MM-DD`. Localhost-only igual que los demás dev-tools. No hay cron — se llama manualmente cuando hay quota disponible.

**Progreso:** No guarda estado interno. La idempotencia viene de la BD (`fixtures.id` es el API-Sports fixture ID). Para recorrer semanas completas, llamar el endpoint con fechas consecutivas hacia atrás. Sugerencia: un script local que itere fechas y llame el endpoint en loop, parando si `budget_remaining < CALLS_PER_FIXTURE`.

**Advertencias:**
- `fixture_team_stats.expected_goals` puede ser `NULL` para partidos antiguos — el modelo lo maneja con impute.
- Algunas ligas menores no tienen statistics disponibles en API-Sports — persistir el fixture igual, los stats quedan vacíos.
- No incluir partidos con status distinto a `FT`, `AET`, `PEN` — misma constante `FINISHED_STATUSES` que el pipeline nocturno.

### Feature: Data retention worker

Un job que borra automáticamente fixtures y sus datos relacionados que superen N años de antigüedad, para mantener el tamaño de la BD acotado.

- `N` configurable vía variable de entorno (e.g. `FIXTURE_RETENTION_YEARS=10`).
- Borra en cascada: `fixture_player_stats` → `fixture_lineups` → `fixture_events` → `fixture_team_stats` → `fixtures`.
- Correr como cron mensual o trimestral — no necesita ser frecuente.
- Loggear cuántos fixtures se eliminaron y notificar por Telegram.

---

## Possible improvements

### Known (original)

| # | Area | Issue | Fix |
|---|---|---|---|
| 1 | **Logging** | `print()` everywhere — no log levels, no structured output | Replace with Python `logging` module; use `INFO`/`WARNING`/`ERROR` levels |
| 2 | **Persist pipeline** | Two workers using Redis as staging buffer for data only they consume | Merge into one worker: API → DB directly, skip Redis for events/lineups/player_stats |
| 3 | ~~**Auth**~~ | ✅ Done — single-admin JWT on every router (see **Auth** under Request flow) | |
| 4 | **Error handling** | API-Sports failures are silently swallowed — no retry, no alerting | Add retry with exponential backoff on transient failures; Telegram alert on repeated failure |
| 5 | **Orchestrator resilience** | If orchestrator crashes, no automatic restart | Use Railway's restart policy or a process supervisor |
| 6 | **Migrations** | Alembic runs manually — easy to forget on deploy | Add `alembic upgrade head` as a release command in Railway |
| 7 | **Tests** | No test suite | At minimum: unit tests for `_build_*` methods in persist worker and service layer |

### Critical — Production outage risk

| # | File | Issue | Fix |
|---|---|---|---|
| C1 | `services/match_service.py` | Redis `None` not guarded before `.exists()` / `.setex()` — crashes when Redis is down instead of degrading | Check `if self.r` before every Redis call |
| C2 | `tasks/persist_*.py` (all 3) | Race condition between "check if fixture exists" read and insert — can produce `IntegrityError` under concurrent runs | Use DB-level upsert (`INSERT ON CONFLICT`) |
| C3 | `routes/bet_service.py` | File path traversal in image upload — `extension` taken from filename with no validation | Whitelist allowed extensions; reject filenames with path separators |
| C4 | `tasks/live_matches.py` | After Redis + orchestrator restart, `live_fixture_ids` restored from a potentially stale/empty Redis key | Re-calculate from API on startup instead of relying on persisted state |

### High — Data loss or corruption

| # | File | Issue | Fix |
|---|---|---|---|
| H1 | `services/match_service.py` | On force-refresh API failure, empty list overwrites valid cache data | Skip cache update on API failure; keep old data |
| H2 | `tasks/prewarm_finished_fixtures.py` | Enrichment data (stats, events, lineups) cached to Redis only — Redis loss drops it permanently | Fold into `PersistFinishedFixturesWorker` or write to DB directly |
| H3 | `services/sports_api_client.py` | Partly fixed: the persist workers use `SportsAPIClient(strict=True)`, which raises on failures and on API-Sports' 200-with-`errors` answers (daily limit, bad key), so a fixture is never saved empty; Phase 2 is skipped with a Telegram warning when fewer than 500 calls are left. Every other caller still gets `[]` on failure — an outage looks like "no matches today" | Move the live/cache callers to strict mode where an empty answer would overwrite good data |
| H4 | `orchestrator.py` | No timeout on jobs — if `run_nightly_pipeline()` hangs, next day's job is permanently blocked | Add `timeout=3600` and handle `JobExecutionError` |
| H5 | `main.py` | `create_all()` on startup never checks if Alembic version matches; schema drift goes undetected | Add startup check comparing alembic version to expected |

### Medium — Degraded service or reliability

| # | File | Issue | Fix |
|---|---|---|---|
| M1 | `services/H2HService.py` | N+1 query problem — one `SELECT` per fixture instead of a join | Use `joinedload(Fixture.team_stats)` |
| M2 | `routes/redis.py` | `r.keys("*")` blocks Redis on large datasets | Replace with `r.scan()` pagination |
| M3 | `tasks/live_matches.py`, `tasks/prewarm_*.py` | TTL constants redefined in multiple files with different values — keys silently overwrite each other's TTL | Centralize all TTL constants in `utils/constants.py` |
| M4 | `orchestrator.py` | `PrewarmRecentMatchesWorker` and `PrewarmFinishedFixturesWorker` imported but never scheduled | Decide if they should run nightly; if so, add to pipeline |
| M5 | `orchestrator.py` | No broad exception handler — non-keyboard exceptions crash the scheduler silently | Add `except Exception` handler; log and exit cleanly |
| M6 | `utils/database.py` | SQLAlchemy engine uses default pool settings — no size limit or timeout configured | Add `pool_size`, `max_overflow`, `pool_timeout` |

### Low — Code quality and maintainability

| # | File | Issue | Fix |
|---|---|---|---|
| L1 | `routes/leagues.py:72–74` | Orphaned `from datetime import datetime` + `...` from incomplete refactoring | Remove dead lines |
| L2 | `tasks/persist_*.py` (all 3) | ~80% code duplication across workers | Extract shared `_persist_fixture()` utility into base class |
| L3 | `tasks/live_matches.py`, `tasks/persist_*.py` | Magic numbers (`timedelta(hours=3)`, `last=5`, etc.) with no named constants | Move to named constants with explanatory comments |
| L4 | `tasks/persist_*.py` | Individual `db.add()` + `db.commit()` per fixture instead of bulk insert | Use `bulk_insert_mappings()` for team_stats, events, lineups, player_stats |
| L5 | `services/notification_service.py` | `send_message()` returns nothing — callers cannot know if notification failed | Return a boolean so callers can retry or escalate |
| L6 | All tasks | Emoji in `print()` calls are not machine-parseable; blocks structured log monitoring | Use `logging` module with `INFO`/`WARNING`/`ERROR` levels |
| L7 | All routes | Most endpoints have no `response_model` — Swagger shows `dict` instead of a schema | Add `response_model` to all route decorators |
| L8 | `services/odds_service.py` | `ALLOWED_BOOKMAKERS` is hardcoded — adding a bookmaker requires a code change | Move to env var or DB config table |
| L9 | `services/sports_api_client.py` | Never reads `X-RateLimit-*` response headers — quota exhaustion is a surprise | Parse headers; warn when approaching limit |

---

## ML feature notes

The fixture persistence tables are designed for training match outcome prediction models.

- **Core features** live in `fixture_team_stats` joined with `fixtures` — start here.
- **Form features** (last N matches per team) are a rolling window query over `fixtures` ordered by `date_utc`.
- **xG** (`expected_goals`) is the highest-signal single feature but is nullable — handle its absence gracefully.
- **Lineup features** (key player absent, formation change) require `fixture_lineups`.
- **Goal timing** (scoring first, comeback wins) requires `fixture_events`.
- Player-level features add noise in small datasets — weight `fixture_player_stats` only once you have 1,000+ matches persisted.
