#!/usr/bin/env python3
"""Check morning source readiness and actual public JSON, without rewriting data."""
import argparse
import concurrent.futures
import json
import os
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from daily_work_plan import verified_no_change
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
HOST = 'https://wisestats.bet/'


def require_collection(value, now):
    observed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    local = now.astimezone(ZoneInfo('America/New_York'))
    boundary = local.replace(hour=2, minute=0, second=0, microsecond=0)
    if observed < boundary or observed > now:
        raise ValueError('No verified collection since 2:00 a.m. Eastern: ' + value)


def plan(sport, root, now, *, allow_retained_boxes=False, retained=None):
    paths = []
    retained_boxes = False
    unchanged = verified_no_change(sport, Path(os.environ.get("WISESTATS_PLAN_ROOT", root)), now)
    if sport == 'nfl':
        ranking = json.loads((root / 'data/nfl-rankings.json').read_text())
        if not unchanged: require_collection(ranking['as_of'], now)
        paths = ['data/dashboard.json', 'data/nfl-rankings.json', 'data/nfl-season-leaders.json']
    elif sport == 'nba':
        dashboard = json.loads((root / 'nba/dashboard/data/dashboard.json').read_text())
        if not unchanged: require_collection(dashboard['updated_at'], now)
        yesterday = (now.astimezone(ZoneInfo('America/New_York')).date()).toordinal() - 1
        from datetime import date
        if not unchanged and dashboard['freshness']['checked_through'] != str(date.fromordinal(yesterday)):
            raise ValueError('NBA has not checked all previous-day games')
        paths = ['nba/dashboard/data/dashboard.json', 'nba/dashboard/data/completed-games.json',
                 'nba/teams/data/current-season.json', 'nba/teams/data/current-schedule.json', 'nba/rankings/data/nba-team-rankings.json']
    else:
        names = ['results', 'boxes', 'players', 'metrics'] if sport == 'cbb' else ['results', 'metrics', 'players', 'strength']
        for name in names:
            component = json.loads((root / f'data/{sport}/pipeline/{name}.json').read_text())
            if not unchanged: require_collection(component['collected_at'], now)
            if component.get('pending') or (name == 'results' and component.get('retained_schedules')):
                if allow_retained_boxes and sport == 'cbb' and name in ('boxes', 'players', 'metrics'):
                    retained_boxes = True
                else:
                    raise ValueError(sport + ' ' + name + ': source items are still pending; see component diagnostics')
        if sport == 'cbb':
            paths = ['cbb/dashboard/data/dashboard.json', 'cbb/dashboard/data/completed-games.json',
                     'data/cbb/strength-rankings.json', 'data/cbb/metric-ranks.json',
                     'data/cbb/division-one-season-leaders.json']
            paths += [str(p.relative_to(root)) for p in (root / 'data/cbb/teams').glob('*.json')]
        else:
            paths = ['cfb-dashboard-preview/data/dashboard.json', 'data/current_rankings.json',
                     'data/cfb-season-leaders.json', f'data/cfb/details/{now.year}.json']
    if sport == 'nba':
        paths += [str(p.relative_to(root)) for p in (root / 'nba/teams/data').glob('*-season-details.json')]
    elif sport == 'cfb':
        paths += [str(p.relative_to(root)) for p in (root / 'data/cfb/teams').glob('*.json')]
    elif sport == 'nfl':
        paths += [str(p.relative_to(root)) for p in (root / 'data/team-history').glob('*.json')]
    if sport != 'nfl':
        availability = f'data/dashboard-availability/{sport}.json'
        try:
            require_collection(json.loads((root / availability).read_text())['checked_at'], now)
        except Exception as exc:
            raise ValueError('availability: ' + str(exc)) from exc
        paths.append(availability)
    if retained_boxes:
        # Component jobs retain validated data when individual inputs lag.
        for path in paths:
            if not json.loads((root / path).read_text()):
                raise ValueError('Missing retained CBB payload: ' + path)
        if retained is not None:
            retained.add(sport)
        print('::warning::CBB inputs pending; publishing available verified payloads with the pending status intact.')
    return paths


def compare(path, root, host, fetch=None):
    expected = json.loads((root / path).read_text())
    def request():
        url = host + path + '?morning_audit=' + str(time.time_ns())
        req = urllib.request.Request(url, headers={'Cache-Control': 'no-cache', 'User-Agent': 'BetWise-Morning-Audit/1'})
        with urllib.request.urlopen(req, timeout=20) as response:
            return json.load(response)
    actual = (fetch or request)()
    if actual != expected:
        raise ValueError(path + ': live publication differs from the repository snapshot')
    return path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--sport', choices=['all', 'cbb', 'cfb', 'nba', 'nfl'], default='all')
    parser.add_argument('--source-only', action='store_true', help='Validate source readiness before handing publication to WiseStats')
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--report', type=Path, help='Write per-sport source/live status for selective recovery')
    args = parser.parse_args()
    sports = ['cbb', 'cfb', 'nba'] if args.sport == 'all' else [args.sport]
    failures = []
    report = {}
    for sport in sports:
        try:
            retained = set()
            paths = plan(sport, args.root, datetime.now(timezone.utc),
                         allow_retained_boxes=args.source_only, retained=retained)
            report[sport] = {'source': 'retained' if sport in retained else 'ready', 'live': 'unchecked'}
            if args.source_only:
                if sport in retained:
                    continue
                print(sport + ': morning source inputs ready; final live publication is verified separately by the publisher')
                continue
            host = 'https://wisestats.bet/nfl/' if sport == 'nfl' else HOST
            # Hosting can lag a successful commit. Retry the entire snapshot check,
            # but never accept a timestamp alone as proof of deployment.
            for attempt in range(5):
                try:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                        list(pool.map(lambda path: compare(path, args.root, host), paths))
                    break
                except Exception:
                    if attempt == 4:
                        raise
                    time.sleep(15)
            report[sport]['live'] = 'ready'
            print(sport + ': morning inputs ready; ' + str(len(paths)) + ' public files match')
        except Exception as exc:
            report.setdefault(sport, {'source': 'missing', 'live': 'unchecked'})
            report[sport]['error'] = str(exc)
            failures.append(sport + ': ' + str(exc))
    if args.report:
        args.report.write_text(json.dumps(report, indent=2) + '\n')
    if failures:
        raise SystemExit('\n'.join(failures))


if __name__ == '__main__':
    main()
