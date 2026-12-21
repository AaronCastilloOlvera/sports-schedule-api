import time
import os
from datetime import datetime, timedelta, timezone

import pytz
from dotenv import load_dotenv

from services.match_service import MatchService
from services.notification_service import NotificationService
from services.sports_api_client import SportsAPIClient, ApiSportsError, ApiSportsAccountError
from tasks.fixture_builders import FixtureBuilder
from tasks.fixture_persist import try_save_fixture, new_counts, counts_text, check_time, OutOfTime
from tasks.filters import is_youth_match
from utils.database import SessionLocal
from models.fixture import Fixture

load_dotenv()

FINISHED_STATUSES = {"FT", "AET", "PEN"}
days_for_h2h = int(os.getenv("H2H_DAYS", 2))


class PersistH2HFixturesWorker:

    def __init__(self):
        self.local_tz = pytz.timezone('America/Mexico_City')
        self.api_client = SportsAPIClient(strict=True)
        self.notification_service = NotificationService()
        self.builder = FixtureBuilder()

    def persist_h2h_fixtures(self, deadline: float = None):
        local_time = datetime.now(self.local_tz).strftime("%H:%M:%S")
        print(f"PERSIST H2H 🚀 {local_time} - Persisting H2H fixtures for upcoming matches")

        counts = new_counts()
        db = SessionLocal()
        try:
            match_service = MatchService(db)
            today = datetime.now(timezone.utc)

            pairs_seen = set()

            for i in range(days_for_h2h):
                target_date = (today + timedelta(days=i)).strftime("%Y-%m-%d")
                matches = match_service.get_matches_by_date(target_date)

                for match in matches.get("data", []):
                    home_id = match["teams"]["home"]["id"]
                    away_id = match["teams"]["away"]["id"]
                    pair = tuple(sorted([home_id, away_id]))

                    if pair in pairs_seen:
                        continue
                    pairs_seen.add(pair)

                    check_time(deadline)
                    self._persist_pair(db, pair[0], pair[1], counts, deadline)
                    time.sleep(0.5)

            self.notification_service.send_message(
                f"✅ ⚽ Task Executed: H2H Fixtures Persisted ({counts_text(counts)})"
            )
            print(f"PERSIST H2H ✅ Done. {counts_text(counts)}.")

        except OutOfTime:
            self.notification_service.send_message(
                f"⏱️ ⚽ H2H Fixtures Persist out of time, the rest goes next run ({counts_text(counts)})"
            )
            print(f"PERSIST H2H ⏱️ Out of time. {counts_text(counts)}.")
        except ApiSportsAccountError as e:
            self.notification_service.send_message(
                f"⚠️ ⚽ H2H Fixtures Persist stopped: {e} ({counts_text(counts)})"
            )
            print(f"PERSIST H2H ⚠️ Stopped: {e}")
        except Exception as e:
            print(f"PERSIST H2H 🚨 Error: {e}")
        finally:
            db.close()

    def _persist_pair(self, db, team1: int, team2: int, counts: dict, deadline: float = None) -> None:
        try:
            h2h_fixtures = self.api_client.get_headtohead_matches(team1, team2, last=10)
        except ApiSportsAccountError:
            raise
        except ApiSportsError as e:
            print(f"  -> ⚠️ Skipping pair {team1}-{team2}: {e}")
            return

        finished = [
            f for f in h2h_fixtures
            if f.get("fixture", {}).get("status", {}).get("short") in FINISHED_STATUSES
            and not is_youth_match(f)
        ]

        for match in finished:
            if db.query(Fixture).filter(Fixture.id == match["fixture"]["id"]).first():
                counts["skipped"] += 1
                continue
            check_time(deadline)
            try_save_fixture(db, self.api_client, self.builder, match, counts, "H2H fixture")
