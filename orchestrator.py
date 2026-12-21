import asyncio
import logging
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from tasks.prewarm_h2h import PrewarmCacheWorker
from tasks.live_matches import LiveWorker
from tasks.prewarm_odds import PrewarmOddsWorker
from tasks.prewarm_bet_radar import BetRadarPrewarmWorker
from tasks.prewarm_mlb_radar import MLBRadarPrewarmWorker
from tasks.prewarm_nfl_radar import NFLRadarPrewarmWorker
from tasks.prewarm_nba_radar import NBARadarPrewarmWorker
from tasks.persist_finished_fixtures import PersistFinishedFixturesWorker
from tasks.persist_h2h_fixtures import PersistH2HFixturesWorker
from tasks.persist_recent_matches import PersistRecentMatchesWorker
from services.notification_service import NotificationService
from services.sports_api_client import persist_budget_problem
from dotenv import load_dotenv
import os

logging.basicConfig(level=logging.INFO, format='[%(asctime)s] %(levelname)s - %(message)s')
logging.getLogger('apscheduler').setLevel(logging.WARNING)
logger = logging.getLogger('Orchestrator')

load_dotenv()
minutes_interval = int(os.getenv("WORKER_INTERVAL_MINUTES", 5))
pipeline_hour = int(os.getenv("PIPELINE_HOUR", 0))
pipeline_minute = int(os.getenv("PIPELINE_MINUTE", 15))
# A steady night uses ~380 calls; the free plan's 100/day never passes this.
MIN_REQUESTS_TO_PERSIST = 500

prewarm_worker = PrewarmCacheWorker()
odds_worker = PrewarmOddsWorker()
scout_worker = BetRadarPrewarmWorker()
mlb_radar_worker = MLBRadarPrewarmWorker()
nfl_radar_worker = NFLRadarPrewarmWorker()
nba_radar_worker = NBARadarPrewarmWorker()
persist_worker = PersistFinishedFixturesWorker()
persist_h2h_worker = PersistH2HFixturesWorker()
persist_recent_worker = PersistRecentMatchesWorker()
live_worker = LiveWorker()


async def run_nightly_pipeline():
    """
    Full nightly pipeline (00:15 MX). Two phases:
      Phase 1 — Redis/prep: populate caches and in-memory state
      Phase 2 — DB: persist historical data using phase 1 output
    Steps run sequentially; each awaits completion before the next starts.
    """
    logger.info("🌙 Nightly pipeline starting...")

    # Phase 1 — Redis / prep
    await asyncio.to_thread(prewarm_worker.prewarm_match_schedules)
    await asyncio.to_thread(live_worker.calculate_live_windows)
    await asyncio.to_thread(odds_worker.prewarm_odds)
    await asyncio.to_thread(scout_worker.prewarm_scout)
    # MLB/NFL/NBA Radar — Redis-only, misma fuente gratuita para los tres
    # (site.api.espn.com), no tocan la BD. Los tres corren TODAS las noches
    # sin condicionar al calendario de cada deporte — no-op limpio en noches
    # sin juegos (fuera de temporada, All-Star break, etc.).
    await asyncio.to_thread(mlb_radar_worker.prewarm_mlb_radar)
    await asyncio.to_thread(nfl_radar_worker.prewarm_nfl_radar)
    await asyncio.to_thread(nba_radar_worker.prewarm_nba_radar)

    # Phase 2 — DB persist, only with enough API-Sports calls left (a lapsed plan drops to 100/day)
    problem = await asyncio.to_thread(persist_budget_problem, MIN_REQUESTS_TO_PERSIST)
    if problem:
        logger.warning(f"Persist skipped: {problem}")
        await asyncio.to_thread(NotificationService().send_message, f"⚠️ Persist skipped: {problem}")
    else:
        await asyncio.to_thread(persist_recent_worker.persist_recent_matches)
        await asyncio.to_thread(persist_h2h_worker.persist_h2h_fixtures)
        await asyncio.to_thread(persist_worker.persist_finished_fixtures)

    logger.info("🌙 Nightly pipeline complete.")


async def main():
    scheduler = AsyncIOScheduler(job_defaults={'max_instances': 1})

    scheduler.add_job(
        run_nightly_pipeline,
        CronTrigger(hour=pipeline_hour, minute=pipeline_minute, timezone='America/Mexico_City'),
        id='nightly_pipeline',
        name='Nightly Pipeline',
        replace_existing=True
    )

    scheduler.add_job(
        live_worker.run_live_update,
        IntervalTrigger(minutes=minutes_interval),
        id='live_update_worker',
        name='Live Update Worker',
        replace_existing=True
    )

    logger.info("✅ Orchestrator configuration complete.")

    logger.info("Executing initial window calculation...")
    live_worker.calculate_live_windows()

    scheduler.start()

    try:
        await asyncio.Event().wait()
    except (KeyboardInterrupt, SystemExit):
        logger.info("🛑 Shutting down Orchestrator safely...")
        scheduler.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
