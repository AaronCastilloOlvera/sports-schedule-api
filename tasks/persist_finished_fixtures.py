from datetime import datetime, timedelta

import pytz

from services.match_service import MatchService
from services.notification_service import NotificationService
from services.sports_api_client import SportsAPIClient, ApiSportsAccountError
from tasks.fixture_builders import FixtureBuilder
from tasks.fixture_persist import try_save_fixture, new_counts, counts_text, check_time, OutOfTime
from tasks.filters import is_youth_match
from utils.database import SessionLocal
from models.fixture import Fixture

FINISHED_STATUSES = {"FT", "AET", "PEN"}
# Days back to look, yesterday first. A night that runs out of time or calls leaves some
# fixtures behind; the next nights pick them up. Already saved ones cost no API calls.
LOOKBACK_DAYS = 3


class PersistFinishedFixturesWorker:

    def __init__(self):
        self.local_tz = pytz.timezone('America/Mexico_City')
        self.notification_service = NotificationService()
        self.api_client = SportsAPIClient(strict=True)
        self.builder = FixtureBuilder()

    def persist_finished_fixtures(self, date: str = None, deadline: float = None):
        today = datetime.now(self.local_tz)
        dates = [date] if date else [
            (today - timedelta(days=d)).strftime("%Y-%m-%d") for d in range(1, LOOKBACK_DAYS + 1)
        ]
        print(f"PERSIST FINISHED 🚀 {today.strftime('%H:%M:%S')} - Persisting finished fixtures for {', '.join(dates)}")

        counts = new_counts()
        db = SessionLocal()
        try:
            match_service = MatchService(db)
            for day in dates:
                matches = match_service.get_matches_by_date(day)
                finished = [
                    m for m in matches.get("data", [])
                    if m.get("fixture", {}).get("status", {}).get("short") in FINISHED_STATUSES
                    and not is_youth_match(m)
                ]
                print(f" -> {day}: {len(finished)} finished fixtures found")

                for match in finished:
                    if db.query(Fixture).filter(Fixture.id == match["fixture"]["id"]).first():
                        counts["skipped"] += 1
                        continue
                    check_time(deadline)
                    try_save_fixture(db, self.api_client, self.builder, match, counts, "fixture")

            self.notification_service.send_message(
                f"✅ ⚽ Task Executed: Finished Fixtures Persisted ({counts_text(counts)})"
            )
            print(f"PERSIST FINISHED ✅ Done. {counts_text(counts)}.")

        except OutOfTime:
            self.notification_service.send_message(
                f"⏱️ ⚽ Finished Fixtures Persist out of time, the rest goes next run ({counts_text(counts)})"
            )
            print(f"PERSIST FINISHED ⏱️ Out of time. {counts_text(counts)}.")
        except ApiSportsAccountError as e:
            self.notification_service.send_message(
                f"⚠️ ⚽ Finished Fixtures Persist stopped: {e} ({counts_text(counts)})"
            )
            print(f"PERSIST FINISHED ⚠️ Stopped: {e}")
        except Exception as e:
            print(f"PERSIST FINISHED 🚨 Error: {e}")
        finally:
            db.close()
