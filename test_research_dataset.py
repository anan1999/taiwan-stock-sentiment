import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
import json
from datetime import datetime
AS_OF=datetime.fromisoformat("2026-12-13T10:00:00+08:00")
from research_dataset import build

class DatasetTests(unittest.TestCase):
    def test_time_gate(self):
        with TemporaryDirectory() as temp:
            root=Path(temp);(root/"data").mkdir()
            records=[]
            for number,meta in enumerate([{},{"fetched_at":"2026-12-13T09:01:00+08:00"},
                {"fetched_at":"2026-12-13T08:59:00+08:00"},
                {"source_type":"historical_backfill","fetched_at":"2026-12-13T08:59:00+08:00"}]):
                records.append(dict({"a_ID":number,"c_標題":str(number),"f_內文":"合成",
                                     "d_日期":"Sun Dec 13 08:00:00 2026"},**meta))
            (root/"data"/"20261213.json").write_text(json.dumps(records),encoding="utf8")
            strict=build(root,scorer=lambda s:[3,1,1,1],as_of=AS_OF)
            self.assertEqual(strict["counts"],dict(unknown=1,late=1,unverified=1,backfilled=1))
            self.assertEqual(strict["signals"],[])
            explore=build(root,True,lambda s:[3,1,1,1],as_of=AS_OF)
            self.assertEqual(explore["counts"]["included"],4)

    def test_impossible_capture_and_duplicate_order(self):
        from datetime import datetime
        from research_dataset import classify
        posted=datetime.fromisoformat("2026-12-13T08:00:00+08:00")
        cutoff=datetime.fromisoformat("2026-12-13T09:00:00+08:00")
        self.assertEqual(classify({"fetched_at":"2026-12-13T07:00:00+08:00"},cutoff,posted),"unknown")
        with TemporaryDirectory() as tmp:
            root=Path(tmp);(root/"data").mkdir()
            base={"a_ID":1,"c_標題":"fixture","f_內文":"合成","d_日期":"Sun Dec 13 08:00:00 2026"}
            for order in [(0,1),(1,0)]:
                rows=[dict(base,fetched_at=["2026-12-13T09:01:00+08:00","2026-12-13T08:15:00+08:00"][i]) for i in order]
                (root/"data"/"20261213.json").write_text(json.dumps(rows),encoding="utf8")
                self.assertEqual(len(build(root,scorer=lambda t:[1,0,0,0],snapshot_loader=lambda r:rows,as_of=AS_OF)["signals"]),1)

    def test_open_window_not_a_finished_daily_signal(self):
        from datetime import datetime
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            row={"source_url":"https://www.ptt.cc/bbs/Stock/M.1234567890.A.123.html",
                 "c_標題":"fixture","f_內文":"合成","d_日期":"Sun Dec 13 15:00:00 2026",
                 "fetched_at":"2026-12-13T15:01:00+08:00","source_type":"live_snapshot"}
            result=build(root,scorer=lambda t:[1,0,0,0],snapshot_loader=lambda r:[row],
                         as_of=datetime.fromisoformat("2026-12-13T16:00:00+08:00"))
            self.assertEqual(result["signals"],[])
            self.assertEqual(result["counts"]["pending_window"],1)

    def test_latest_snapshot_uses_absolute_time(self):
        from datetime import datetime
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            row={"source_url":"https://www.ptt.cc/bbs/Stock/M.1234567890.A.123.html",
                 "c_標題":"fixture","d_日期":"Sun Dec 13 07:00:00 2026",
                 "source_type":"live_snapshot"}
            old=dict(row,fetched_at="2026-12-13T08:00:00+08:00",f_內文="old")
            new=dict(row,fetched_at="2026-12-13T00:30:00+00:00",f_內文="new")
            result=build(root,scorer=lambda t:[1,0,0,0] if "new" in t else [0,1,0,0],
                         snapshot_loader=lambda r:[old,new],as_of=datetime.fromisoformat("2026-12-13T10:00:00+08:00"))
            self.assertEqual(result["signals"][0]["value"],100)
