import time

from services.sports_api_client import ApiSportsAccountError

# A steady night uses ~380 calls; the free plan's 100/day never passes this.
MIN_REQUESTS_TO_PERSIST = 500


class OutOfTime(Exception):
    """The run's deadline passed. Raised between fixtures, never in the middle of one."""


def check_time(deadline: float | None) -> None:
    """deadline is a time.time() value, or None for no limit (Railway, dev tools)."""
    if deadline is not None and time.time() >= deadline:
        raise OutOfTime()


def fetch_and_save_fixture(db, api_client, builder, match) -> None:
    """Fetch the four detail parts of a finished fixture and save it with them in one commit.

    api_client must be strict: if any call fails this raises before anything is written,
    so the fixture stays absent and the next run fetches it again. A fixture saved with
    parts missing because of an API error would be skipped forever as already in the db.
    """
    fixture_id = match["fixture"]["id"]
    home_team_id = match["teams"]["home"]["id"]

    time.sleep(0.6)
    raw_stats = api_client.get_fixture_statistics(fixture_id)
    time.sleep(0.6)
    raw_events = api_client.get_fixture_events(fixture_id)
    time.sleep(0.6)
    raw_lineups = api_client.get_fixture_lineups(fixture_id)
    time.sleep(0.6)
    raw_player_stats = api_client.get_fixture_player_statistics(fixture_id)

    try:
        db.add(builder.build_fixture(match))
        if raw_stats:
            for row in builder.build_team_stats(fixture_id, home_team_id, raw_stats):
                db.add(row)
        if raw_events:
            for row in builder.build_events(fixture_id, raw_events):
                db.add(row)
        if raw_lineups:
            for row in builder.build_lineups(fixture_id, raw_lineups):
                db.add(row)
        if raw_player_stats:
            for row in builder.build_player_stats(fixture_id, raw_player_stats):
                db.add(row)
        db.commit()
        db.expunge_all()
    except Exception:
        db.rollback()
        raise


def try_save_fixture(db, api_client, builder, match, counts: dict, label: str) -> None:
    """fetch_and_save_fixture, counting the outcome. Only an account error (daily limit,
    bad key) propagates, because it stops the whole run; any other failure skips this one."""
    fixture_id = match["fixture"]["id"]
    try:
        fetch_and_save_fixture(db, api_client, builder, match)
        counts["saved"] += 1
        print(f"  -> Persisted {label} {fixture_id}")
    except ApiSportsAccountError:
        raise
    except Exception as e:
        counts["failed"] += 1
        print(f"  -> ⚠️ Failed to persist {label} {fixture_id}, will retry next run: {e}")


def new_counts() -> dict:
    return {"saved": 0, "skipped": 0, "failed": 0}


def counts_text(counts: dict) -> str:
    return f"{counts['saved']} saved, {counts['skipped']} already in db, {counts['failed']} failed"
