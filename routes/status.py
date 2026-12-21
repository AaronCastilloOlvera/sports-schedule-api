import os
from fastapi import APIRouter, HTTPException

from services.sports_api_client import SportsAPIClient, ApiSportsError

router = APIRouter(prefix="/status", tags=["status"])


@router.get("/usage")
def get_api_usage():
    if not os.getenv("API_KEY") or not os.getenv("API_URL"):
        raise HTTPException(
            status_code=500,
            detail="API_KEY or API_URL is not set in environment variables.",
        )

    # Answered with 200 either way so the menu can show why there's no count.
    # Once the daily limit is used up, /status itself only returns that error.
    try:
        status = SportsAPIClient().get_status()
    except ApiSportsError as e:
        return {"requests": None, "error": str(e)}

    req = status.get("requests", {}) if isinstance(status, dict) else {}
    current = req.get("current", 0)
    limit_day = req.get("limit_day", 0)
    return {
        "requests": {
            "current": current,
            "limit_day": limit_day,
            "remaining": limit_day - current,
        },
        "error": None,
    }
