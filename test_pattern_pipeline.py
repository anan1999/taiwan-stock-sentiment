import copy
import unittest
import dashboard
import pattern_watch


class PatternProjectionTests(unittest.TestCase):
    def report(self):
        analyzed=pattern_watch.analyze([])
        limits=dict(analyzed['limits'])
        limits.update(dict.fromkeys((*pattern_watch.SOURCE_LIMIT_NAMES,'unsupported_dashboard_rows','unmatched_dashboard_rows'),0))
        return dict(schema_version=1,counts=analyzed['counts'],settings=analyzed['settings'],limits=limits,
                    rows={'0':['near_duplicate']},checked_rows=['0','1'])

    def test_valid_projection_and_uncertain_limits_do_not_mutate(self):
        report=self.report()
        report['limits']['near_truncated']=True
        before=copy.deepcopy(report)
        dashboard.validate_patterns(report,2)
        self.assertEqual(report,before)

    def test_rejects_private_fields_and_unmapped_candidates(self):
        bad=[]
        r=self.report();r['author']='synthetic-private';bad.append(r)
        r=self.report();r['counts']['author']='synthetic-private';bad.append(r)
        r=self.report();r['limits']['missing_authors']='synthetic-private';bad.append(r)
        r=self.report();r['rows']['2']=['near_duplicate'];bad.append(r)
        r=self.report();r['checked_rows']=['0','0'];bad.append(r)
        r=self.report();r['rows']['0']=['<img>'];bad.append(r)
        r=self.report();r['rows']['0']=['near_duplicate','near_duplicate'];bad.append(r)
        r=self.report();r['settings']['near_threshold']=0.1;bad.append(r)
        for report in bad:
            with self.subTest(report=report):
                with self.assertRaises(ValueError):
                    dashboard.validate_patterns(report,2)
