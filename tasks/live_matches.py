import json
import time
from datetime import datetime, timedelta, timezone
from dotenv import load_dotenv
from dateutil import parser
from utils.database import SessionLocal
from utils.redis_client import get_redis_connection
from services.match_service import MatchService
from services.sports_api_client import SportsAPIClient
from services.bet_radar_service import (
  settle_pick, FINISHED_STATUSES, VOID_STATUSES, NOT_STARTED_STATUSES,
)
import models
import os
import pytz

load_dotenv()

MATCHES_DATE_TTL  = 432000   # 5 days  — matches:date:{YYYY-MM-DD}
H2H_TTL           = 864000   # 10 days — h2h:teams:{id1}&{id2}
RECENT_MATCHES_TTL = 86400   # 24 h    — team_recent_matches:{team_id}
STATS_TTL          = 2592000 # 30 days — fixture_stats:{fixture_id}
PICK_RESULTS_TTL   = 2592000 # 30 days — bet_radar:results:{YYYY-MM-DD}, same as the picks themselves
GRADE_LOOKBACK     = timedelta(hours=6)  # stop polling a fixture that never reached a final status
IDS_PER_CALL       = 20      # API-Sports max for /fixtures?ids=
# Worker state lives in Redis so it survives restarts and runs on Lambda, where every
# invocation may be a fresh process.
WINDOWS_TTL        = 172800  # 2 days — live:windows:{YYYY-MM-DD}, yesterday's still covers late kickoffs
PENDING_TTL        = 3600    # 1 h    — live:games_pending
TRACKING_TTL       = 600     # 10 min — live:tracking_ids


class LiveWorker:
  def __init__(self):
    self.local_tz = pytz.timezone('America/Mexico_City')
    self.active_windows = []
    self.active_games_pending = False
    self.live_fixture_ids = set()  # IDs tracked as in-play last cycle
    self.IN_PLAY_STATUSES = {'1H', 'HT', '2H', 'ET', 'BT', 'P', 'LIVE', 'INT'}
    self.api_client = SportsAPIClient()

  def calculate_live_windows(self):
    """Calculates today's match schedules and creates active time windows."""
    print("[WINDOWS] 🕵️‍♂️ Searching for today's matches...")
    db = SessionLocal()
    try:
      match_service = MatchService(db)
      today_str = datetime.now(self.local_tz).strftime("%Y-%m-%d")

      response = match_service.get_matches_by_date(today_str)
      matches = response.get("data", [])

      if not matches:
          print("[WINDOWS] 💤 No matches scheduled for today.")
          self.active_windows = []
          self._save_windows(today_str, [])
          return

      windows = []
      for match in matches:
          start_time = parser.parse(match["fixture"]["date"])
          start_local = start_time.astimezone(self.local_tz)
          if start_local.strftime("%Y-%m-%d") != today_str:
              continue
          windows.append([start_time, start_time + timedelta(hours=3)])

      windows.sort(key=lambda x: x[0])
      merged_windows = []
      for w in windows:
          if not merged_windows:
              merged_windows.append(w)
          else:
              last_window = merged_windows[-1]
              if w[0] <= last_window[1]:
                  last_window[1] = max(last_window[1], w[1])
              else:
                  merged_windows.append(w)

      self.active_windows = merged_windows
      self._save_windows(today_str, merged_windows)
      print(f"[WINDOWS] ✅ Planning complete. {len(merged_windows)} active windows for today.")

      total_active_minutes = 0
      for start_time, end_time in self.active_windows:
        duration = (end_time - start_time).total_seconds() / 60
        total_active_minutes += duration
        start_local = start_time.astimezone(self.local_tz).strftime("%H:%M")
        end_local = end_time.astimezone(self.local_tz).strftime("%H:%M")
        print(f"[WINDOWS] 🕒 ActiveWindow: {start_local} - {end_local} (Local Time)")

      minutes_interval = int(os.getenv("WORKER_INTERVAL_MINUTES", 5))
      estimated_requests = int(total_active_minutes / minutes_interval)

      print(f"\n[WINDOWS] " + "-"*40)
      print(f"[WINDOWS] 📈 DAILY API CONSUMPTION ESTIMATE 📈")
      print(f"[WINDOWS] " + "-"*40)
      print(f"[WINDOWS] ⏱️ Refresh Interval : Every {minutes_interval} minutes")
      print(f"[WINDOWS] ⏳ Total Active Time: {int(total_active_minutes // 60)}h {int(total_active_minutes % 60)}m")
      print(f"[WINDOWS] 📡 Estimated Requests: ~{estimated_requests} API calls")
      print(f"[WINDOWS] " + "-"*40 + "\n")

    except Exception as e:
        print(f"[WINDOWS ERROR] ❌ {str(e)}")
    finally:
        db.close()

  def _save_windows(self, date_str, windows):
    r, _ = get_redis_connection()
    if r is None:
      return
    r.setex(f"live:windows:{date_str}", WINDOWS_TTL,
            json.dumps([[start.isoformat(), end.isoformat()] for start, end in windows]))

  def _load_state(self, r):
    """Reads the windows, pending flag and tracked ids from Redis. Today's windows are
    computed if missing (from the cached schedule); yesterday's keep late kickoffs covered."""
    today = datetime.now(self.local_tz).date()
    if not r.exists(f"live:windows:{today.isoformat()}"):
      self.calculate_live_windows()
    windows = []
    for day in (today - timedelta(days=1), today):
      raw = r.get(f"live:windows:{day.isoformat()}")
      if raw:
        windows += [[datetime.fromisoformat(a), datetime.fromisoformat(b)] for a, b in json.loads(raw)]
    self.active_windows = windows
    self.active_games_pending = r.get("live:games_pending") in ("1", b"1")
    raw_ids = r.get("live:tracking_ids")
    self.live_fixture_ids = set(json.loads(raw_ids)) if raw_ids else set()

  def _refresh_post_match_caches(self, r, fid, base_matches):
    """Refreshes H2H and recent-match caches for a just-finished fixture."""
    if fid not in base_matches:
      return
    match_data = base_matches[fid]
    home_id = match_data["teams"]["home"]["id"]
    away_id = match_data["teams"]["away"]["id"]

    # H2H
    ids = sorted([home_id, away_id])
    h2h_key = f"h2h:teams:{ids[0]}&{ids[1]}"
    r.delete(h2h_key)
    time.sleep(0.6)
    h2h_data = self.api_client.get_headtohead_matches(ids[0], ids[1])
    if h2h_data:
      r.setex(h2h_key, H2H_TTL, json.dumps(h2h_data))
      print(f"[WORKER] ✅ H2H refreshed ({ids[0]} vs {ids[1]}).")

    # Recent matches for home and away team
    for team_id in (home_id, away_id):
      team_key = f"team_recent_matches:{team_id}"
      r.delete(team_key)
      time.sleep(0.6)
      fixtures = self.api_client.get_team_last_matches(team_id, last=5)
      if not fixtures:
        print(f"[WORKER] ⚠️ No recent fixtures for team {team_id}. Skipping.")
        continue
      enriched = []
      for fixture in fixtures:
        fixture_id = fixture["fixture"]["id"]
        stats_key  = f"fixture_stats:{fixture_id}"
        cached = r.get(stats_key)
        if cached:
          stats = json.loads(cached)
        else:
          time.sleep(0.6)
          stats = self.api_client.get_fixture_statistics(fixture_id)
          if stats:
            r.setex(stats_key, STATS_TTL, json.dumps(stats))
        enriched.append({**fixture, "statistics": stats or []})
      r.setex(team_key, RECENT_MATCHES_TTL, json.dumps(enriched))
      print(f"[WORKER] ✅ Recent matches refreshed for team {team_id}.")

  @staticmethod
  def _stat_total(statistics, stat_type):
    """Home + away value for one stat type; None when the league has no stats coverage."""
    if not statistics or len(statistics) < 2:
      return None
    total = 0
    for team in statistics:
      entry = next((s for s in team.get("statistics", []) if s.get("type") == stat_type), None)
      if entry is None:
        return None
      total += int(entry.get("value") or 0)
    return total

  def _grade_suggestion(self, suggestion, fixture, now):
    status = fixture["fixture"]["status"]
    short = status.get("short")
    goals = fixture.get("goals") or {}
    corners = self._stat_total(fixture.get("statistics"), "Corner Kicks")
    cards = self._stat_total(fixture.get("statistics"), "Yellow Cards")
    final = short in FINISHED_STATUSES

    picks = []
    for p in suggestion.get("top_picks", []):
      base = {"market": p["market"], "side": p["side"], "line": p.get("line")}
      if short in VOID_STATUSES:
        picks.append({**base, "state": "void", "actual": None, "margin": None})
      elif short in NOT_STARTED_STATUSES:
        picks.append({**base, "state": "pending", "actual": None, "margin": None})
      else:
        picks.append({**base, **settle_pick(p["market"], p["side"], p.get("line"),
                                            goals.get("home"), goals.get("away"), corners, cards, final)})

    return {
      "status": short,
      "elapsed": status.get("elapsed"),
      "home_goals": goals.get("home"),
      "away_goals": goals.get("away"),
      "corners": corners,
      "yellow_cards": cards,
      # Stats can still be revised by API-Sports after FT; the nightly DB persist is the definitive source.
      "final": final or short in VOID_STATUSES,
      "updated_at": now.isoformat(),
      "picks": picks,
    }

  def _grade_bet_radar_picks(self, r, lookback=GRADE_LOOKBACK):
    """
    Grades BetRadar picks for fixtures that already kicked off and aren't
    settled yet, fetching them in batches of IDS_PER_CALL. Yesterday is
    included so late kickoffs that cross midnight still get settled.
    A wider `lookback` backfills fixtures the regular ticks missed.
    """
    now = datetime.now(timezone.utc)
    today = datetime.now(self.local_tz).date()

    due = {}  # date_str -> [suggestion, ...]
    results_by_date = {}
    for date_str in ((today - timedelta(days=1)).isoformat(), today.isoformat()):
      raw = r.get(f"bet_radar:{date_str}")
      if not raw:
        continue
      results = json.loads(r.get(f"bet_radar:results:{date_str}") or "{}")
      results_by_date[date_str] = results
      for s in json.loads(raw).get("suggestions", []):
        if not s.get("top_picks") or results.get(str(s["fixture_id"]), {}).get("final"):
          continue
        kickoff = parser.parse(s["date"])
        if now - lookback <= kickoff <= now:
          due.setdefault(date_str, []).append(s)

    fixture_ids = sorted({s["fixture_id"] for picks in due.values() for s in picks})
    if not fixture_ids:
      return

    fixtures = {}
    for i in range(0, len(fixture_ids), IDS_PER_CALL):
      time.sleep(0.6)
      for f in self.api_client.get_fixtures_by_ids(fixture_ids[i:i + IDS_PER_CALL]):
        fixtures[f["fixture"]["id"]] = f

    settled = 0
    for date_str, suggestions in due.items():
      results = results_by_date[date_str]
      for s in suggestions:
        fixture = fixtures.get(s["fixture_id"])
        if not fixture:
          continue
        entry = self._grade_suggestion(s, fixture, now)
        results[str(s["fixture_id"])] = entry
        settled += entry["final"]
      r.setex(f"bet_radar:results:{date_str}", PICK_RESULTS_TTL, json.dumps(results))

    calls = -(-len(fixture_ids) // IDS_PER_CALL)
    print(f"[WORKER] 🎯 Graded picks for {len(fixtures)}/{len(fixture_ids)} fixture(s) "
          f"({calls} API call(s), {settled} now final).")

  def run_live_update(self):
    """
    Fetches /fixtures?live=all, filters to favorite leagues, and merges rich
    match data (events, statistics, score, status) into the existing Redis
    schedule cache without overwriting base schedule fields.
    """
    r, redis_error = get_redis_connection()
    if r is None:
      print(f"[WORKER] ⚠️ Redis unavailable: {redis_error}. Skipping update.")
      return

    # ── 1. Load windows, pending flag and tracked ids from Redis ────────────
    self._load_state(r)

    current_time_utc = datetime.now(timezone.utc)
    is_scheduled_time = any(start <= current_time_utc <= end for start, end in self.active_windows)

    if not self.active_windows and not self.active_games_pending:
      print("[WORKER] 💤 No matches today. Worker will sleep all day.")
      return

    if not (is_scheduled_time or self.active_games_pending):
      print(f"[WORKER] 💤 Outside active windows (UTC {current_time_utc.strftime('%H:%M')}). Skipping.")
      return

    print(f"[WORKER] ⚽ Active window (UTC {current_time_utc.strftime('%H:%M:%S')}). Fetching live data...")

    db = SessionLocal()
    try:
      # ── 2. Resolve favorite league IDs from DB ─────────────────────────────
      favorite_ids = {
        league.id
        for league in db.query(models.League).filter(models.League.is_favorite == True).all()
      }

      # ── 3. Fetch all globally live fixtures ────────────────────────────────
      live_fixtures = self.api_client.get_live_fixtures()

      # ── 4. Filter to favorite leagues only ─────────────────────────────────
      live_favorites = [
        f for f in live_fixtures
        if f.get("league", {}).get("id") in favorite_ids
      ]

      print(f"[WORKER] 📡 {len(live_fixtures)} live globally, {len(live_favorites)} in favorite leagues.")

      # ── 5. Update active_games_pending and detect finished fixtures ─────────
      current_ids = {f["fixture"]["id"] for f in live_favorites}
      finished_ids = self.live_fixture_ids - current_ids  # were live, now gone

      self.live_fixture_ids = current_ids
      r.setex("live:tracking_ids", TRACKING_TTL, json.dumps(list(current_ids)))

      self.active_games_pending = any(
        f.get("fixture", {}).get("status", {}).get("short") in self.IN_PLAY_STATUSES
        for f in live_favorites
      )
      r.setex("live:games_pending", PENDING_TTL, "1" if self.active_games_pending else "0")

      # Some fixtures dropped out of the live feed — fetch their final events
      # then force-refresh so FT status is written (events are preserved).
      if finished_ids:
        print(f"[WORKER] 🏁 {len(finished_ids)} fixture(s) just finished. Fetching final events...")
        today_str = datetime.now(self.local_tz).strftime("%Y-%m-%d")
        cache_key  = f"matches:date:{today_str}"
        raw = r.get(cache_key)
        if raw:
          base_matches = {m["fixture"]["id"]: m for m in json.loads(raw)}
          for fid in finished_ids:
            time.sleep(0.6)
            final_events = self.api_client.get_fixture_events(fid)
            if fid in base_matches:
              base_matches[fid]["events"] = final_events
              print(f"[WORKER] ✅ fixture {fid} → {len(final_events)} final event(s) captured.")
          remaining_ttl = r.ttl(cache_key)
          ttl = remaining_ttl if remaining_ttl > 0 else MATCHES_DATE_TTL
          r.setex(cache_key, ttl, json.dumps(list(base_matches.values())))

          print(f"[WORKER] 🔄 Refreshing H2H and recent-match caches...")
          for fid in finished_ids:
            self._refresh_post_match_caches(r, fid, base_matches)

        match_service = MatchService(db)
        match_service.get_matches_by_date(today_str, force_refresh=True)
        print("[WORKER] ✅ FT status captured.")

      # Isolated so a grading failure never blocks the live score merge below.
      try:
        self._grade_bet_radar_picks(r)
      except Exception as e:
        print(f"[WORKER ERROR] ❌ Pick grading failed: {e}")

      if not live_favorites:
        print("[WORKER] 💤 No live matches in favorite leagues.")
        return

      # ── 6. Merge rich data into existing Redis schedule ────────────────────
      today_str = datetime.now(self.local_tz).strftime("%Y-%m-%d")
      cache_key = f"matches:date:{today_str}"

      raw = r.get(cache_key)
      if raw is None:
        print(f"[WORKER] ⚠️ No base schedule in Redis for {today_str}. Cannot merge.")
        return

      base_matches = {m["fixture"]["id"]: m for m in json.loads(raw)}

      updated = 0
      for live_match in live_favorites:
        fid = live_match["fixture"]["id"]
        if fid not in base_matches:
          continue

        base = base_matches[fid]
        # Overwrite status/elapsed but keep static base fields (date, venue, referee).
        base["fixture"] = {**base["fixture"], **live_match["fixture"]}
        base["goals"]      = live_match.get("goals",      base.get("goals"))
        base["score"]      = live_match.get("score",      base.get("score"))
        base["events"]     = live_match.get("events",     [])
        base["statistics"] = live_match.get("statistics", [])
        updated += 1

      # Preserve whatever TTL remains; fall back to the standard 5-day TTL.
      remaining_ttl = r.ttl(cache_key)
      ttl = remaining_ttl if remaining_ttl > 0 else MATCHES_DATE_TTL
      r.setex(cache_key, ttl, json.dumps(list(base_matches.values())))

      print(f"[WORKER] ✅ Merged live data for {updated} fixture(s) into {cache_key}.")
      print(f"[WORKER] Active games still pending: {self.active_games_pending}")

    except Exception as e:
      print(f"[WORKER ERROR] ❌ {str(e)}")
    finally:
      db.close()
