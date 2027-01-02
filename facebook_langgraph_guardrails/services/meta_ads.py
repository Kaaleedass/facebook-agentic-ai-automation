"""Meta Marketing API integration for creating paused Page-engagement ads."""
from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests


class MetaAdsError(RuntimeError):
    """A Meta Marketing API request failed."""


def _graph_base() -> str:
    version = os.getenv("FACEBOOK_API_VERSION", "v26.0").strip()
    return f"https://graph.facebook.com/{version}"


def _required_settings() -> tuple[str, str, str]:
    account_id = os.getenv("META_AD_ACCOUNT_ID", "").strip()
    account_id = account_id.removeprefix("act_")
    page_id = os.getenv("FACEBOOK_PAGE_ID", "").strip()
    token = (os.getenv("META_ACCESS_TOKEN", "").strip()
             or os.getenv("FACEBOOK_PAGE_ACCESS_TOKEN", "").strip())
    missing = [name for name, value in (
        ("META_AD_ACCOUNT_ID", account_id),
        ("FACEBOOK_PAGE_ID", page_id),
        ("META_ACCESS_TOKEN or FACEBOOK_PAGE_ACCESS_TOKEN", token),
    ) if not value]
    if missing:
        raise MetaAdsError("Missing Meta Ads configuration: " + ", ".join(missing) + ". Add these values to .env; do not paste tokens into chat or source code.")
    return account_id, page_id, token


def _request(method: str, path: str, token: str, *, data=None, files=None) -> dict[str, Any]:
    try:
        response = requests.request(
            method,
            f"{_graph_base()}/{path.lstrip('/')}",
            data={**(data or {}), "access_token": token},
            files=files,
            timeout=90,
        )
        try:
            payload = response.json()
        except ValueError:
            payload = {}
    except requests.RequestException as exc:
        raise MetaAdsError(f"Could not reach Meta Marketing API: {exc}") from exc
    if not response.ok or payload.get("error"):
        error = payload.get("error") or {}
        message = error.get("message") or f"Meta API returned HTTP {response.status_code}."
        code = error.get("code")
        subcode = error.get("error_subcode")
        user_title = error.get("error_user_title")
        user_message = error.get("error_user_msg")
        error_data = error.get("error_data")
        trace_id = error.get("fbtrace_id")
        suffix = f" (code {code}, subcode {subcode})" if code or subcode else ""
        details = []
        if user_title:
            details.append(f"Meta title: {user_title}")
        if user_message:
            details.append(f"Meta details: {user_message}")
        if error_data:
            details.append(f"Meta error data: {error_data}")
        if trace_id:
            details.append(f"Meta trace ID: {trace_id}")
        detail_text = " | " + " | ".join(details) if details else ""
        raise MetaAdsError(message + suffix + detail_text)
    return payload


def create_paused_page_engagement_ad(
    *,
    image_path: str,
    message: str,
    daily_budget_inr: float,
    duration_days: int,
    country: str = "IN",
    age_min: int = 18,
    age_max: int = 65,
    run_id: str = "",
) -> dict[str, Any]:
    """Create campaign, ad set, creative and ad, all PAUSED.

    The ad set end_time is set from creation time. If activation is delayed,
    the configured end date does not move automatically.
    """
    account_id, page_id, token = _required_settings()
    image = Path(image_path)
    if not image.is_file():
        raise MetaAdsError("The approved post image file is missing.")
    if not message or not message.strip():
        raise MetaAdsError("The approved post caption is empty.")
    if daily_budget_inr <= 0:
        raise MetaAdsError("Daily budget must be greater than zero.")
    if not 1 <= int(duration_days) <= 365:
        raise MetaAdsError("Campaign duration must be between 1 and 365 days.")
    if not 18 <= int(age_min) <= int(age_max) <= 65:
        raise MetaAdsError("Age range must be between 18 and 65, with minimum not above maximum.")
    country = country.strip().upper()
    if len(country) != 2 or not country.isalpha():
        raise MetaAdsError("Country must be a two-letter ISO country code, for example IN.")

    stamp = datetime.now(timezone.utc)
    suffix = (run_id or str(int(time.time())))[:12]
    campaign_name = f"AI Page Engagement - {suffix}"
    end_time = stamp + timedelta(days=int(duration_days))

    # Meta expects the account currency's minor unit. INR uses paise.
    daily_budget_minor = int(round(float(daily_budget_inr) * 100))
    if daily_budget_minor < 100:
        raise MetaAdsError("Daily budget is below ₹1.00. Increase the daily budget.")

    created: dict[str, Any] = {"status": "PAUSED", "campaign_id": None, "adset_id": None, "creative_id": None, "ad_id": None}
    campaign = _request("POST", f"act_{account_id}/campaigns", token, data={
        "name": campaign_name,
        "objective": "OUTCOME_ENGAGEMENT",
        "status": "PAUSED",
        "special_ad_categories": "[]",
        "is_adset_budget_sharing_enabled": False,
    })
    campaign_id = campaign.get("id")
    if not campaign_id:
        raise MetaAdsError("Meta did not return a campaign ID.")
    created["campaign_id"] = str(campaign_id)

    try:
        adset = _request("POST", f"act_{account_id}/adsets", token, data={
            "name": f"Page engagement - {suffix}",
            "campaign_id": str(campaign_id),
            "daily_budget": str(daily_budget_minor),
            "billing_event": "IMPRESSIONS",
            "optimization_goal": "POST_ENGAGEMENT",
            "bid_strategy": "LOWEST_COST_WITHOUT_CAP",
            "targeting": __import__("json").dumps({
                "geo_locations": {"countries": [country]},
                "age_min": int(age_min),
                "age_max": int(age_max),
                "publisher_platforms": ["facebook"],
                "facebook_positions": ["feed", "story"],
            }),
            "start_time": (stamp + timedelta(minutes=10)).isoformat(),
            "end_time": end_time.isoformat(),
            "status": "PAUSED",
        })
        adset_id = adset.get("id")
        if not adset_id:
            raise MetaAdsError("Meta did not return an ad set ID.")
        created["adset_id"] = str(adset_id)

        with image.open("rb") as image_file:
            image_result = _request("POST", f"act_{account_id}/adimages", token,
                                    files={"filename": (image.name, image_file, "application/octet-stream")})
        image_entries = image_result.get("images") or {}
        image_hash = next((item.get("hash") for item in image_entries.values() if item.get("hash")), None)
        if not image_hash:
            raise MetaAdsError("Meta did not return an uploaded ad image hash.")

        creative = _request("POST", f"act_{account_id}/adcreatives", token, data={
            "name": f"Approved Page creative - {suffix}",
            "object_story_spec": __import__("json").dumps({
                "page_id": page_id,
                "link_data": {
                    "image_hash": image_hash,
                    "message": message[:5000],
                    "link": f"https://www.facebook.com/{page_id}",
                },
            }),
        })
        creative_id = creative.get("id")
        if not creative_id:
            raise MetaAdsError("Meta did not return an ad creative ID.")
        created["creative_id"] = str(creative_id)

        ad = _request("POST", f"act_{account_id}/ads", token, data={
            "name": f"Approved Page ad - {suffix}",
            "adset_id": str(adset_id),
            "creative": __import__("json").dumps({"creative_id": str(creative_id)}),
            "status": "PAUSED",
        })
        ad_id = ad.get("id")
        if not ad_id:
            raise MetaAdsError("Meta did not return an ad ID.")
        created["ad_id"] = str(ad_id)
    except Exception as exc:
        # Campaign and/or ad set may already exist. They were created PAUSED.
        if isinstance(exc, MetaAdsError):
            raise MetaAdsError(f"{exc} Partial paused objects: {created}") from exc
        raise

    created.update({
        "status": "PAUSED",
        "ad_account_id": f"act_{account_id}",
        "page_id": page_id,
        "daily_budget_inr": round(float(daily_budget_inr), 2),
        "duration_days": int(duration_days),
        "country": country,
        "age_min": int(age_min),
        "age_max": int(age_max),
        "scheduled_end_time_utc": end_time.isoformat(),
        "objective": "OUTCOME_ENGAGEMENT",
        "optimization_goal": "POST_ENGAGEMENT",
    })
    return created
