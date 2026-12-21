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
days_for_recent = int(os.getenv("RECENT_MATCHES_DAYS", 2))


class PersistRecentMatchesWorker:

    def __init__(self):
        self.local_tz = pytz.timezone('America/Mexico_City')
        self.api_client = SportsAPIClient(strict=True)
        self.notification_service = NotificationService()
        self.builder = FixtureBuilder()

    def persist_recent_matches(self, deadline: float = None):
        local_time = datetime.now(self.local_tz).strftime("%H:%M:%S")
        print(f"PERSIST RECENT 🚀 {local_time} - Persisting last 5 matches per team")

        counts = new_counts()
        db = SessionLocal()
        try:
            match_service = MatchService(db)
            today = datetime.now(timezone.utc)

            team_ids = set()
            for i in range(days_for_recent):
                target_date = (today + timedelta(days=i)).strftime("%Y-%m-%d")
                matches = match_service.get_matches_by_date(target_date)
                for match in matches.get("data", []):
                    team_ids.add(match["teams"]["home"]["id"])
                    team_ids.add(match["teams"]["away"]["id"])

            print(f" -> {len(team_ids)} unique team(s) found")

            for team_id in team_ids:
                check_time(deadline)
                try:
                    fixtures = self.api_client.get_team_last_matches(team_id, last=5)
                except ApiSportsAccountError:
                    raise
                except ApiSportsError as e:
                    print(f"  -> ⚠️ Skipping team {team_id}: {e}")
                    continue

                finished = [
                    f for f in fixtures
                    if f.get("fixture", {}).get("status", {}).get("short") in FINISHED_STATUSES
                    and not is_youth_match(f)
                ]

                for match in finished:
                    if db.query(Fixture).filter(Fixture.id == match["fixture"]["id"]).first():
                        counts["skipped"] += 1
                        continue
                    check_time(deadline)
                    try_save_fixture(db, self.api_client, self.builder, match, counts, f"fixture (team {team_id})")

                time.sleep(0.6)

            self.notification_service.send_message(
                f"✅ ⚽ Task Executed: Recent Matches Persisted ({counts_text(counts)})"
            )
            print(f"PERSIST RECENT ✅ Done. {counts_text(counts)}.")

        except OutOfTime:
            self.notification_service.send_message(
                f"⏱️ ⚽ Recent Matches Persist out of time, the rest goes next run ({counts_text(counts)})"
            )
            print(f"PERSIST RECENT ⏱️ Out of time. {counts_text(counts)}.")
        except ApiSportsAccountError as e:
            self.notification_service.send_message(
                f"⚠️ ⚽ Recent Matches Persist stopped: {e} ({counts_text(counts)})"
            )
            print(f"PERSIST RECENT ⚠️ Stopped: {e}")
        except Exception as e:
            print(f"PERSIST RECENT 🚨 Error: {e}")
        finally:
            db.close()
