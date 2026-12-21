"""
AWS Lambda entry point for the background jobs that orchestrator.py runs on Railway.

Every invocation runs one task, named in the event: {"task": "persist_finished"}.
  - EventBridge Scheduler sends {"task": "live_update"} every 5 minutes.
  - The nightly Step Functions state machine (infra/main/jobs.tf) sends one task per step,
    so each gets its own 15-minute Lambda limit.
"""
from utils.ssm_secrets import load_ssm_secrets

load_ssm_secrets()

import time  # noqa: E402

from services.notification_service import NotificationService  # noqa: E402
from services.sports_api_client import persist_budget_problem  # noqa: E402
from tasks.fixture_persist import MIN_REQUESTS_TO_PERSIST  # noqa: E402
from tasks.live_matches import LiveWorker  # noqa: E402
from tasks.persist_finished_fixtures import PersistFinishedFixturesWorker  # noqa: E402
from tasks.persist_h2h_fixtures import PersistH2HFixturesWorker  # noqa: E402
from tasks.persist_recent_matches import PersistRecentMatchesWorker  # noqa: E402
from tasks.prewarm_bet_radar import BetRadarPrewarmWorker  # noqa: E402
from tasks.prewarm_h2h import PrewarmCacheWorker  # noqa: E402
from tasks.prewarm_mlb_radar import MLBRadarPrewarmWorker  # noqa: E402
from tasks.prewarm_nba_radar import NBARadarPrewarmWorker  # noqa: E402
from tasks.prewarm_nfl_radar import NFLRadarPrewarmWorker  # noqa: E402
from tasks.prewarm_odds import PrewarmOddsWorker  # noqa: E402

# Persist workers stop between fixtures this long before Lambda's hard limit, so a cut
# never lands mid-save. What's left is picked up by the next run.
PERSIST_STOP_MARGIN_S = 120


def _deadline(context) -> float:
    return time.time() + context.get_remaining_time_in_millis() / 1000 - PERSIST_STOP_MARGIN_S


def _persist_budget(context) -> dict:
    problem = persist_budget_problem(MIN_REQUESTS_TO_PERSIST)
    if problem:
        print(f"Persist skipped: {problem}")
        NotificationService().send_message(f"⚠️ ⚽ Persist skipped: {problem}")
    return {"ok": problem is None}


TASKS = {
    "prewarm_schedules": lambda ctx: PrewarmCacheWorker().prewarm_match_schedules(),
    "live_windows": lambda ctx: LiveWorker().calculate_live_windows(),
    "prewarm_odds": lambda ctx: PrewarmOddsWorker().prewarm_odds(),
    "prewarm_scout": lambda ctx: BetRadarPrewarmWorker().prewarm_scout(),
    "prewarm_mlb_radar": lambda ctx: MLBRadarPrewarmWorker().prewarm_mlb_radar(),
    "prewarm_nfl_radar": lambda ctx: NFLRadarPrewarmWorker().prewarm_nfl_radar(),
    "prewarm_nba_radar": lambda ctx: NBARadarPrewarmWorker().prewarm_nba_radar(),
    "persist_budget": _persist_budget,
    "persist_finished": lambda ctx: PersistFinishedFixturesWorker().persist_finished_fixtures(deadline=_deadline(ctx)),
    "persist_recent": lambda ctx: PersistRecentMatchesWorker().persist_recent_matches(deadline=_deadline(ctx)),
    "persist_h2h": lambda ctx: PersistH2HFixturesWorker().persist_h2h_fixtures(deadline=_deadline(ctx)),
    "live_update": lambda ctx: LiveWorker().run_live_update(),
}


def handler(event, context):
    task = event.get("task")
    if task not in TASKS:
        raise ValueError(f"Unknown task {task!r}. Known: {', '.join(TASKS)}")
    result = TASKS[task](context)
    return result if isinstance(result, dict) else {"task": task}
