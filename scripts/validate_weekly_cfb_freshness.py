#!/usr/bin/env python3
"""Fail closed when a scheduled CFB ranking refresh is stale or regresses.
No ranking weights or model calculations are changed here.
"""
import argparse
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


def postseason_evidence(season, completed, now, newest):
    """Verify feed activity, never use a bowl week or score as a model input."""
    from run_cfb_pipeline import load, verified_games
    from daily_work_plan import ET, PLAN

    snapshot = load(DATA / "cfb/pipeline", "results", max_hours=8)
    if snapshot["season"] != season:
        raise RuntimeError("CFB ranking and result seasons differ")
    plan = json.loads((DATA.parent / PLAN).read_text())
    probe = plan["sports"]["cfb"]
    today = now.astimezone(ET).date()
    checked = datetime.fromisoformat(plan["checked_at"])
    if (probe.get("status") != "checked" or checked.astimezone(ET).date() != today
            or not timedelta(0) <= now - checked <= timedelta(hours=18)
            or plan.get("checked_through") != str(today - timedelta(days=1))):
        raise RuntimeError("CFB daily final-score check is not current")
    archive = {str(g["game_id"]): [g["result"]["home_points"], g["result"]["away_points"]]
               for g in completed}
    if (set(archive) != set(snapshot["completed_game_ids"])
            or max(int(g.get("week") or 0) for g in completed) != snapshot["through_week"]):
        raise RuntimeError("CFB ranking history differs from verified regular season")
    observed = probe["observed_finals"]
    if not observed:
        raise RuntimeError("Missing independent CFB final scores")
    finals = {}
    bowls = []
    for game in verified_games(snapshot["payload"]["team_games"]):
        if not game["completed"]:
            continue
        gid = str(game["id"])
        score = [game["homePoints"], game["awayPoints"]]
        finals[gid] = score
        if game.get("seasonType") == "regular" and (gid in observed or gid in archive):
            if archive.get(gid) != score:
                raise RuntimeError(f"Missing or changed regular-season final: {gid}")
        if (game.get("seasonType") == "postseason" and game.get("season") == season
                and observed.get(gid) == score):
            kickoff = datetime.fromisoformat(game["startDate"].replace("Z", "+00:00"))
            if newest < kickoff <= now and now - kickoff <= timedelta(days=8):
                bowls.append(kickoff)
    if any(finals.get(gid) != scores for gid, scores in archive.items()):
        raise RuntimeError("CFB regular-season finals do not match the current provider snapshot")
    if any(finals.get(gid) != scores for gid, scores in observed.items()):
        raise RuntimeError("CFB all-season snapshot is missing or disagrees with verified finals")
    if not bowls:
        raise RuntimeError(f"CFB results stale: latest regular game {newest.isoformat()}; no recent verified bowl finals")
    return max(bowls)


def check(stage):
    board = json.loads((DATA / "current_rankings.json").read_text())
    season = int(board["season"])
    hist = json.loads((DATA / "historical" / f"{season}.json").read_text())
    completed = [g for g in hist["games"] if g.get("result") and g.get("start_date")]
    if not completed:
        raise RuntimeError("CFB historical archive has no completed games")
    now = datetime.now(timezone.utc)
    played = []
    for game in completed:
        ts = datetime.fromisoformat(game["start_date"].replace("Z", "+00:00"))
        if ts <= now:
            played.append((ts, int(game.get("week") or 0)))
    if not played:
        raise RuntimeError("CFB archive has no past completed games")
    newest = max(ts for ts, week in played)
    if now - newest > timedelta(days=8):
        bowl = postseason_evidence(season, completed, now, newest)
        print(f"CFB postseason feed verified through {bowl.isoformat()}; regular-season model cutoff remains {newest.isoformat()}")
    highest = max(week for ts, week in played)
    current = int(board.get("through_week") or 0)
    if highest < current:
        raise RuntimeError(f"CFB week regressed: source {highest}, published {current}")
    if stage == "output":
        if current != highest:
            raise RuntimeError(f"CFB rankings not advanced: output through_week={current}, latest source week={highest}")
        approved = json.loads((DATA / "experiments" / f"approved_four_unit_{season}.json").read_text())
        if int(approved["through_week"]) != current:
            raise RuntimeError("Approved rating experiment is not aligned with publication")
        if approved["model"] != board.get("model", {}).get("version"):
            raise RuntimeError("Frozen model version mismatch")
        teams = board.get("teams", [])
        if len(teams) < 130 or any(t.get("national_strength_rank") is None for t in teams):
            raise RuntimeError("Missing FBS ratings; refusing publication")
    print(f"CFB {stage} validated: season {season}, completed source week {highest}, board week {current}, newest game {newest.isoformat()}")

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--stage", required=True, choices=("input", "output"))
    check(p.parse_args().stage)
