from datetime import datetime, timedelta

import pytz

from services.match_service import MatchService
from services.notification_service import NotificationService
from services.sports_api_client import SportsAPIClient, ApiSportsAccountError
from tasks.fixture_builders import FixtureBuilder
from tasks.fixture_persist import try_save_fixture, new_counts, counts_text
from tasks.filters import is_youth_match
from utils.database import SessionLocal
from models.fixture import Fixture

FINISHED_STATUSES = {"FT", "AET", "PEN"}


class PersistFinishedFixturesWorker:

    def __init__(self):
        self.local_tz = pytz.timezone('America/Mexico_City')
        self.notification_service = NotificationService()
        self.api_client = SportsAPIClient(strict=True)
        self.builder = FixtureBuilder()

    def persist_finished_fixtures(self, date: str = None):
        yesterday = date or (datetime.now(self.local_tz) - timedelta(days=1)).strftime("%Y-%m-%d")
        local_time = datetime.now(self.local_tz).strftime("%H:%M:%S")
        print(f"PERSIST FINISHED 🚀 {local_time} - Persisting finished fixtures for {yesterday}")

        counts = new_counts()
        db = SessionLocal()
        try:
            match_service = MatchService(db)
            matches = match_service.get_matches_by_date(yesterday)
            finished = [
                m for m in matches.get("data", [])
                if m.get("fixture", {}).get("status", {}).get("short") in FINISHED_STATUSES
                and not is_youth_match(m)
            ]
            print(f" -> {len(finished)} finished fixtures found")

            for match in finished:
                if db.query(Fixture).filter(Fixture.id == match["fixture"]["id"]).first():
                    counts["skipped"] += 1
                    continue
                try_save_fixture(db, self.api_client, self.builder, match, counts, "fixture")

            self.notification_service.send_message(
                f"✅ Task Executed: Finished Fixtures Persisted ({counts_text(counts)})"
            )
            print(f"PERSIST FINISHED ✅ Done. {counts_text(counts)}.")

        except ApiSportsAccountError as e:
            self.notification_service.send_message(
                f"⚠️ Finished Fixtures Persist stopped: {e} ({counts_text(counts)})"
            )
            print(f"PERSIST FINISHED ⚠️ Stopped: {e}")
        except Exception as e:
            print(f"PERSIST FINISHED 🚨 Error: {e}")
        finally:
            db.close()
