"""Synthetic checks for research signals used by the dashboard family."""

from copy import deepcopy
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from shutil import which
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from research_family_data import build_bundle, dashboard_signals, read_dashboard


SIGNALS = {"a", "c", "ai", "stance", "center", "aspect", "vix", "pc", "oi"}
FINISHED = datetime.fromisoformat("2025-05-01T09:00:00+08:00")
NODE = which("node")


def market_days(size):
    start = date(2025, 1, 6)
    days = []
    while len(days) < size:
        if start.weekday() < 5:
            days.append(start.isoformat())
        start += timedelta(days=1)
    return days


def article(day, *, words=None, comments=None, stance=None, ai=None, aspect=None):
    words = words if words is not None else [0, 1, 0, 0]
    comments = comments if comments is not None else [1, 0, 0, 0]
    stance = stance if stance is not None else [1, 1, 0, 0]
    aspect = aspect if aspect is not None else {}
    return [day, "SYNTHETIC TITLE", list(aspect), words, comments, sum(stance),
            0, 0, "fixture", stance, ai, aspect, {}, [0, 0, 0]]


def payload(days, rows):
    return {"market": {day: [100, 1000, 2000] for day in days}, "options": {}, "rows": rows}


def by_date(data, as_of=FINISHED):
    return {key: {row["date"]: row["value"] for row in rows}
            for key, rows in dashboard_signals(data, as_of=as_of).items()}


class DashboardFamilyDataTests(unittest.TestCase):
    def test_decimal_zero_and_numeric_aspect_order_match_dashboard(self):
        days = market_days(2)
        first, second = days
        rows = [
            article(first, ai=0.1, aspect={"1002": -0.4, "1001": 0.3, "1000": 0.1}),
            article(first, ai=0.3),
            article(first, ai=-0.4),
            article(second, aspect={"01002": -0.4, "01001": 0.3, "01000": 0.1}),
        ]
        result = by_date(payload(days, rows))
        self.assertEqual(result["ai"][first], 0)
        self.assertEqual(result["aspect"][first], 0)
        self.assertLess(result["aspect"][second], 0)

    @unittest.skipUnless(NODE, "Node required for browser formula parity")
    def test_all_signals_equal_repository_javascript_on_decimal_fixture(self):
        days = market_days(33)
        rows = []
        for index, day in enumerate(days[7:]):
            rows.extend([
                article(day, words=[1, 0.1, 0, 0], stance=[2, 1, 0, 0], ai=0.1,
                        aspect={"1002": -0.4, "1001": 0.3, "1000": 0.1}),
                article(day, words=[1e-16, 0.3, 0, 0], stance=[2, 1, 0, 0], ai=0.3),
                article(day, words=[1e-16, 0.4, 0, 0], ai=-0.4 if index % 3 else None,
                        aspect={"01002": -0.4, "01001": 0.3, "01000": 0.1}),
            ])
        data = payload(days, rows)
        for index, day in enumerate(days):
            data["market"][day][0] = 100 + index / 10
            data["options"][day] = {"vix": 2 ** 53 + index % 2, "pc": 0.3,
                                    "oi": None if index == 2 else index % 4 / 10}

        root = Path(__file__).resolve().parent
        template = (root / "watch.html").read_text(encoding="utf8")
        helpers = (template[template.index("const avg="):template.index("const signed=")]
                   + template[template.index("function aggregate("):template.index("function render(")])
        source = "\n".join([helpers, (root / "signals.js").read_text(encoding="utf8"),
                            (root / "insights.js").read_text(encoding="utf8")])
        # Only known local source files supply JavaScript. The fixture enters as JSON.
        driver = r"""
const fs = require('node:fs'), vm = require('node:vm');
const {data, source, keys} = JSON.parse(fs.readFileSync(0, 'utf8'));
const result = vm.runInNewContext(source + `
    const dayms = 86400000, dates = Object.keys(data.market).sort();
    const series = new Map([...group(data.rows, row => [row[0]])]
        .map(([day, list]) => [day, aggregate(list)]));
    const days = [...series.keys()].sort();
    deriveSignals(series, days, dates, data.market);
    enrichSeries(data, series, data.rows, dates, '');
    Object.fromEntries(keys.map(key => [key, days.map(date => ({date, value: series.get(date)[key]}))]));
`, {data, keys}, {timeout: 5000});
process.stdout.write(JSON.stringify(result));
"""
        completed = subprocess.run(
            [NODE, "-e", driver],
            input=json.dumps({"data": data, "source": source, "keys": sorted(SIGNALS)}),
            encoding="utf8", capture_output=True, timeout=20,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = dashboard_signals(data, as_of=FINISHED)
        self.assertEqual(result, json.loads(completed.stdout))
        self.assertEqual(result["vix"][-1]["value"], 0)
        oi = {row["date"]: row["value"] for row in result["oi"]}
        self.assertIsNone(oi[days[21]])
        self.assertIsNotNone(oi[days[24]])

    def test_daily_formulas_and_distinct_aggregation_weights(self):
        days = market_days(18)
        target = days[13]
        history = [article(day, ai=5) for day in days[8:13] for _ in range(3)]
        today = [
            article(target, words=[3, 1, 0, 0], comments=[0, 1, 0, 0],
                    stance=[3, 1, 0, 0], ai=20, aspect={"1001": 40, "1002": 0}),
            article(target, words=[1, 1, 2, 1], comments=[1, 0, 0, 0],
                    stance=[1, 1, 1, 0], ai=-10, aspect={"1002": -10}),
            article(target, words=[0, 1, 0, 0], comments=[0, 0, 0, 1],
                    stance=[2, 1, 0, 0], aspect={"1001": None}),
        ]
        data = payload(days, list(reversed(history + today)))
        data["market"][days[12]][0] = 125
        result = dashboard_signals(data, as_of=FINISHED)

        self.assertEqual(set(result), SIGNALS)
        for rows in result.values():
            self.assertEqual([row["date"] for row in rows], days[8:14])
            self.assertTrue(all(set(row) == {"date", "value"} for row in rows))
        self.assertNotIn("SYNTHETIC TITLE", json.dumps(result))
        values = {key: rows[-1]["value"] for key, rows in result.items()}
        self.assertAlmostEqual(values["a"], -20)
        self.assertAlmostEqual(values["c"], -100 / 3)
        self.assertAlmostEqual(values["ai"], 5)
        self.assertAlmostEqual(values["stance"], 100 / 3)
        self.assertAlmostEqual(values["aspect"], 5)
        # Five ranks are 100, 0, 50, 100, 100. The AI rank uses midranks for ties.
        self.assertAlmostEqual(values["center"], 20)
        self.assertTrue(all(row["value"] is None for row in result["center"][:-1]))

        too_few_articles = {**data, "rows": history + today[:2]}
        too_few_directions = deepcopy(data)
        for row in too_few_directions["rows"]:
            if row[0] == target:
                row[9] = [0, 0, row[5], 0]
        for sparse in (too_few_articles, too_few_directions):
            self.assertIsNone(by_date(sparse)["center"][target])

    def test_center_uses_twenty_observation_days_including_missing_values(self):
        days = market_days(32)
        observed = days[8:30]
        rows = [article(day, stance=[2, 1, 0, 0], ai=0 if i < 5 or i == 21 else None)
                for i, day in enumerate(observed) for _ in range(3)]
        data = payload(days, rows)
        target = observed[-1]
        self.assertIsNone(by_date(data)["center"][target])
        # The earliest nonmissing value is outside the trailing 20 observations.
        # Restoring one in-window AI observation reaches the five-value floor.
        for row in rows:
            if row[0] == observed[5]:
                row[10] = 0
        self.assertAlmostEqual(by_date(data)["center"][target], 0)

    def test_derivative_ranks_exclude_current_date_and_preserve_quote_holes(self):
        days = market_days(25)
        data = payload(days, [article(day) for day in days[20:]])
        data["options"] = {day: {"vix": i, "pc": 20, "oi": 100 - i}
                           for i, day in enumerate(days)}
        data["options"][days[2]]["pc"] = None
        result = by_date(data)

        self.assertIsNone(result["vix"][days[20]])
        self.assertAlmostEqual(result["vix"][days[21]], 50)
        self.assertAlmostEqual(result["oi"][days[21]], -50)
        self.assertIsNone(result["pc"][days[21]])
        self.assertIsNone(result["pc"][days[23]])
        self.assertAlmostEqual(result["pc"][days[24]], 0)

        updated = deepcopy(data)
        for day in days[21:]:
            updated["market"][day][0] = 10_000
            updated["options"][day] = {"vix": 0, "pc": 999, "oi": 999}
        prefix = by_date(updated)
        for key in SIGNALS:
            self.assertEqual(prefix[key][days[21]], result[key][days[21]])

    def test_derivative_prior_close_has_twelve_day_limit(self):
        days = market_days(21)
        last = date.fromisoformat(days[-1])
        within = (last + timedelta(days=12)).isoformat()
        stale = (last + timedelta(days=13)).isoformat()
        data = payload(days, [article(within), article(stale)])
        data["options"] = {day: {"vix": i} for i, day in enumerate(days)}
        result = by_date(data)
        self.assertAlmostEqual(result["vix"][within], 50)
        self.assertIsNone(result["vix"][stale])

    def test_taipei_nine_oclock_cutoff_keeps_only_finished_observations(self):
        days = market_days(5)
        data = payload(days, [article(day) for day in days])
        before = datetime.fromisoformat(days[2] + "T00:59:59+00:00")
        at_cutoff = datetime.fromisoformat(days[2] + "T01:00:00+00:00")
        for key in SIGNALS:
            self.assertEqual(list(by_date(data, before)[key]), days[:2])
            self.assertEqual(list(by_date(data, at_cutoff)[key]), days[:3])
        with self.assertRaises(ValueError):
            dashboard_signals(data, as_of=datetime(2025, 1, 9, 10))

    def test_rejects_invalid_rows_even_when_they_are_after_the_cutoff(self):
        days = market_days(5)
        invalid_rows = [
            article("20250110"), article(days[-1])[:-1],
            article(days[-1], words=[True, 1, 0, 0]),
            article(days[-1], comments=[0, -1, 0, 0]),
            article(days[-1], ai=float("nan")),
            article(days[-1], aspect={"1001": float("inf")}),
        ]
        for row in invalid_rows:
            with self.subTest(row=row):
                with self.assertRaises(ValueError):
                    dashboard_signals(payload(days, [row]), as_of=datetime.fromisoformat(
                        days[2] + "T09:00:00+08:00"))


class DashboardFamilyBundleTests(unittest.TestCase):
    def test_json_payload_never_interprets_scripts_and_rejects_ambiguous_input(self):
        data_open = '<script type="application/json" id="data">'
        script_close = '</script>'
        with TemporaryDirectory() as temp:
            path = Path(temp) / "dashboard.html"
            html = ('<script>throw new Error("fixture");</script>' + data_open
                    + '{"rows":[],"market":{}}' + script_close).encode("utf8")
            path.write_bytes(html)
            data, digest = read_dashboard(path)
            self.assertEqual(data, {"rows": [], "market": {}})
            self.assertEqual(digest, sha256(html).hexdigest())

            invalid = (
                data_open + '{"rows":[{"value":0,"value":1}]}' + script_close,
                data_open + '{"rows":[NaN]}' + script_close,
                data_open + '{}' + script_close + data_open + '{}' + script_close,
                data_open + '{}',
                '<script id="other" ID="data" type="application/json">{}</script>',
                '<script id="data" type="text/javascript" TYPE="application/json">{}</script>',
            )
            for markup in invalid:
                with self.subTest(markup=markup):
                    path.write_text(markup, encoding="utf8")
                    with self.assertRaises(ValueError):
                        read_dashboard(path)

    def test_bundle_keeps_dashboard_values_in_exploration(self):
        days = market_days(3)
        day = days[-1]
        data = payload(days, [article(day, ai=12)])
        strict = {"signals": [{"date": day, "value": 0}], "input_sha256": "fixture-digest",
                  "counts": {"verified": 1}}
        with TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "dashboard.html"
            path.write_text('<script id="data" type="application/json">' + json.dumps(data)
                            + '</script>', encoding="utf8")
            with patch("research_family_data.build", return_value=strict) as build:
                result = build_bundle(root, now=FINISHED)
                build.assert_called_once_with(root=root, exploratory=False, as_of=FINISHED)

        point = result["signal_sets"]["point_in_time"]
        exploratory = result["signal_sets"]["exploratory"]
        self.assertEqual(set(point), SIGNALS)
        self.assertEqual(point["a"], strict["signals"])
        self.assertTrue(all(point[key] is None for key in SIGNALS - {"a"}))
        self.assertEqual(exploratory["a"], [{"date": day, "value": -100}])
        self.assertEqual(exploratory["ai"], [{"date": day, "value": 12}])
        self.assertEqual(set(result["inputs"]["strict_unavailable_signals"]), SIGNALS - {"a"})
        self.assertEqual(result["inputs"]["strict_input_sha256"], strict["input_sha256"])
        self.assertNotIn("SYNTHETIC TITLE", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
