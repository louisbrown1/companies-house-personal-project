"""Compare retrieval routes on the same discovered profiles; does not publish ratings.

uv run python tests/benchmark_review_retrieval.py --output output/review-comparison-new
Requires the browser dependency group and an installed Edge/Chromium browser.
"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from time import monotonic

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))


async def run(profiles, output):
    from agent_ui.review_browser import capture_profile, parse_snapshot, same_profile
    from agent_ui.review_ratings import fetch_rating, tavily_rating_fallback
    from agent_ui.review_sentiment import profile_identity

    output.mkdir(parents=True, exist_ok=False)
    result = {
        "status": "running",
        "purpose": "Same-profile retrieval comparison; no report publication",
        "limitations": "Profile leads supplied independently of application discovery. Branch/brand association is not legal-entity verification. Browser caches disabled.",
        "profiles": [],
    }
    path = output / "results.json"

    def save():
        path.write_text(json.dumps(result, indent=2), encoding="utf-8")

    save()
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
            for case in profiles:
                provider, url, name = case["provider"], case["url"], case["profile_name"]
                if not same_profile(url, url, provider):
                    raise ValueError("Invalid profile URL")
                row = {
                    **case,
                    "pipeline_identity": profile_identity(
                        name, case["company_name"], url, provider
                    ),
                }
                result["profiles"].append(row)
                start = monotonic()
                row["direct"] = {
                    **await fetch_rating(client, url, provider, name),
                    "seconds": round(monotonic() - start, 3),
                }
                save()
                # Force the route for a controlled comparison, even when direct succeeds.
                search = {
                    "providers": [
                        {
                            "provider": provider,
                            "results": [
                                {
                                    "url": url,
                                    "title": name,
                                    "aggregate": {"status": "page_unavailable"},
                                }
                            ],
                        }
                    ]
                }
                start = monotonic()
                if os.getenv("TAVILY_API_KEY"):
                    await tavily_rating_fallback(search, name)
                    row["tavily"] = {
                        **search["providers"][0]["results"][0]["aggregate"],
                        "usage": search.get("rating_fallback"),
                        "seconds": round(monotonic() - start, 3),
                    }
                else:
                    row["tavily"] = {"status": "not_configured"}
                save()
                start = monotonic()
                try:
                    snapshot = await capture_profile(url, provider)
                    snapshot_path = output / f"{case['case_id']}-snapshot.json"
                    snapshot_path.write_text(snapshot.model_dump_json(indent=2), encoding="utf-8")
                    row["browser"] = {
                        **parse_snapshot(snapshot, name, provider, url),
                        "snapshot": snapshot_path.name,
                    }
                except Exception as exc:
                    row["browser"] = {"status": "fetch_failed", "reason": type(exc).__name__}
                row["browser"]["seconds"] = round(monotonic() - start, 3)
                save()
                print(
                    case["case_id"],
                    {route: row[route]["status"] for route in ("direct", "tavily", "browser")},
                    flush=True,
                )
        result["status"] = "completed"
    except BaseException as exc:
        result.update(status="interrupted", error_type=type(exc).__name__)
        raise
    finally:
        save()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profiles", type=Path, default=ROOT / "tests/fixtures/review_browser_profiles.json"
    )
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    load_dotenv(ROOT / ".env")
    asyncio.run(run(json.loads(arguments.profiles.read_text()), arguments.output))
