"""Validate the separate all-game feed without advancing the weekly model."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import validate_weekly_cfb_freshness as validator
from daily_work_plan import ET, PLAN
from run_cfb_pipeline import save, write


class FreshnessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / "data"
        patcher = patch.object(validator, "DATA", self.data)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.now = datetime.now(timezone.utc)
        self.season = self.now.year
        today = self.now.astimezone(ET).date()
        self.plan = dict(checked_at=self.now.isoformat(), checked_through=str(today - timedelta(days=1)),
                         sports={"cfb": dict(status="checked", observed_finals={"1":[21,14], "2":[17,10]})})
        self.reg = dict(id=1, season=self.season, seasonType="regular", completed=True,
                        homePoints=21, awayPoints=14, startDate=(self.now-timedelta(days=13)).isoformat(), week=15)
        self.bowl = dict(self.reg, id=2, week=1, seasonType="postseason", homePoints=17,
                         awayPoints=10, startDate=(self.now-timedelta(days=2)).isoformat())
        self.game = dict(game_id="1", start_date=self.reg["startDate"], week=15,
                         result=dict(home_points=21, away_points=14))
        self.board = dict(season=self.season, through_week=15, model={"version":"frozen"},
                          teams=[{"national_strength_rank":i+1} for i in range(130)])

    def save(self):
        write(self.data / "current_rankings.json", self.board)
        write(self.data / "historical" / f"{self.season}.json", {"games":[self.game]})
        write(self.data / "experiments" / f"approved_four_unit_{self.season}.json",
              dict(through_week=15, model="frozen"))
        write(self.root / PLAN, self.plan)
        save(self.data / "cfb/pipeline", "results", {"team_games":[self.reg,self.bowl]},
             completed_game_ids=["1"], through_week=15)

    def test_verified_bowl_does_not_reset_regular_week(self):
        self.save()
        validator.check("input")
        validator.check("output")

    def test_stale_or_invalid_postseason_cannot_cover_regular_archive(self):
        self.save()
        for changes in [dict(completed=False),dict(awayPoints=None),dict(seasonType="regular"),
                        dict(startDate=(self.now-timedelta(days=9)).isoformat()),
                        dict(startDate=(self.now+timedelta(days=1)).isoformat()),
                        dict(season=self.season-1),dict(homePoints=20)]:
            with self.subTest(changes=changes),patch.dict(self.bowl,changes):
                self.save()
                with self.assertRaises(RuntimeError):
                    validator.check("input")

    def test_missing_final_and_stale_receipt_rejected(self):
        self.plan['sports']['cfb']['observed_finals']['3']=[33,10]
        self.save()
        with self.assertRaises(RuntimeError): validator.check("input")
        del self.plan['sports']['cfb']['observed_finals']['3']
        self.plan['checked_at']=(self.now-timedelta(days=1)).isoformat()
        self.save()
        with self.assertRaises(RuntimeError): validator.check("input")

    def test_archive_correction_cannot_be_hidden_by_a_bowl(self):
        self.game["result"]["home_points"]=31
        self.save()
        with self.assertRaises(RuntimeError): validator.check("input")

    def test_stale_snapshot_rejected(self):
        self.save()
        path = self.data / "cfb/pipeline/results.json"
        snapshot = json.loads(path.read_text())
        snapshot["collected_at"]=(self.now-timedelta(days=2)).isoformat()
        write(path, snapshot)
        with self.assertRaises(ValueError): validator.check("input")

    def test_week_and_model_guards_remain_active(self):
        for changes in [dict(through_week=16),dict(through_week=14),dict(model={"version":"new"}),dict(teams=[])]:
            with self.subTest(changes=changes),patch.dict(self.board,changes):
                self.save()
                with self.assertRaises(RuntimeError): validator.check("output")

    def test_regular_season_needs_no_postseason_files(self):
        self.game["start_date"]=self.bowl["startDate"]
        self.save()
        (self.root/PLAN).unlink()
        validator.check("output")
