import os
import requests
from utils.constants import HEADERS

# API-Sports reports these with HTTP 200 and `response: []`: no call can succeed until the
# daily quota resets (requests) or the key is fixed (token), so a run should stop, not go on.
ACCOUNT_ERROR_KEYS = {"requests", "token"}


class ApiSportsError(Exception):
  """A call failed, or API-Sports answered with an error in its `errors` field."""


class ApiSportsAccountError(ApiSportsError):
  """Daily request limit used up or bad API key: every further call will fail too."""


class SportsAPIClient:
  def __init__(self, strict: bool = False):
    """strict=False returns [] on any failure, as live and cache callers expect.
    strict=True raises ApiSportsError, so a caller that saves data permanently can tell
    an empty answer apart from a failed one."""
    self.base_url = f"https://{os.getenv('API_URL')}"
    self.headers = HEADERS
    self.strict = strict

  def _get(self, path: str, params: dict, what: str, strict: bool = None):
    try:
      response = requests.get(f"{self.base_url}/{path}", headers=self.headers, params=params, timeout=30)
      response.raise_for_status()
      body = response.json()
    except (requests.RequestException, ValueError) as e:
      error = ApiSportsError(f"{what}: {e}")
    else:
      errors = body.get("errors")
      if not errors:
        return body.get("response", [])
      is_account = isinstance(errors, dict) and ACCOUNT_ERROR_KEYS & errors.keys()
      error = (ApiSportsAccountError if is_account else ApiSportsError)(f"{what}: {errors}")

    if self.strict if strict is None else strict:
      raise error
    print(f"Error fetching {error}")
    return []

  def get_status(self) -> dict:
    """Plan and usage. /status doesn't count against the quota, but once the daily limit
    is used up it answers with that error too, so this raises ApiSportsAccountError then."""
    return self._get("status", {}, "API status", strict=True)

  def get_fixtures_by_date(self, date: str):
    """Fetch fixtures for a specific date from the external API."""
    print(f"Fetching fixtures for date {date} from API...")
    return self._get("fixtures", {"date": date, "timezone": "America/Mexico_City"}, f"fixtures for date {date}")

  def get_team_last_matches(self, team_id: int, last: int = 10):
    return self._get("fixtures", {"team": team_id, "last": last}, f"last matches for team {team_id}")

  def get_fixtures_by_ids(self, fixture_ids: list):
    """Full fixtures (score, events, statistics) for up to 20 ids in one call."""
    ids = "-".join(str(fid) for fid in fixture_ids)
    return self._get("fixtures", {"ids": ids}, f"fixtures by ids {fixture_ids}")

  def get_fixture_statistics(self, fixture_id: int):
    return self._get("fixtures/statistics", {"fixture": fixture_id}, f"statistics for fixture {fixture_id}")

  def get_fixture_events(self, fixture_id: int):
    """Fetch the complete event list for a single fixture."""
    return self._get("fixtures/events", {"fixture": fixture_id}, f"events for fixture {fixture_id}")

  def get_live_fixtures(self):
    """Fetch all currently live fixtures. Response includes events and statistics."""
    return self._get("fixtures", {"live": "all"}, "live fixtures")

  def get_headtohead_matches(self, team1: int, team2: int, last: int = 10):
    return self._get(
      "fixtures/headtohead", {"h2h": f"{team1}-{team2}", "last": last},
      f"head-to-head matches for teams {team1} and {team2}",
    )

  def get_fixture_lineups(self, fixture_id: int):
    return self._get("fixtures/lineups", {"fixture": fixture_id}, f"lineups for fixture {fixture_id}")

  def get_fixture_player_statistics(self, fixture_id: int):
    return self._get("fixtures/players", {"fixture": fixture_id}, f"player stats for fixture {fixture_id}")

  def get_odds_by_fixture(self, fixture_id: int):
    """Fetch betting odds for a specific fixture."""
    return self._get("odds", {"fixture": fixture_id}, f"odds for fixture {fixture_id}")


def persist_budget_problem(min_remaining: int) -> str | None:
  """Why the nightly persist shouldn't start, or None if there are enough calls left.
  With a lapsed plan the account drops to the free 100/day, which never passes."""
  try:
    status = SportsAPIClient().get_status()
  except ApiSportsError as e:
    return str(e)
  requests_info = status.get("requests", {}) if isinstance(status, dict) else {}
  remaining = requests_info.get("limit_day", 0) - requests_info.get("current", 0)
  if remaining < min_remaining:
    return f"only {remaining} of {requests_info.get('limit_day', 0)} daily calls left (needs {min_remaining})"
  return None
