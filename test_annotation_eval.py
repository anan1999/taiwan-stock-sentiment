import json
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from annotation_eval import agreement, evaluate
from annotation_workbench import dataset_hash


def labels_for(emotion="neutral", stance="neutral", irony="no"):
    return {"emotion": emotion, "stance": stance, "irony": irony}


class AnnotationEvalTests(unittest.TestCase):
    def setUp(self):
        assigned_splits = (
            ("train-1", "train", "2026-11-01"),
            ("validation-1", "validation", "2026-11-02"),
            ("test-1", "test", "2026-11-03"),
            ("test-2", "test", "2026-11-04"),
            ("test-3", "test", "2026-11-05"),
            ("test-4", "test", "2026-11-06"),
        )
        items = [
            {"id": key, "group_id": f"group-{key}", "text": f"synthetic-text-{key}", "day": day, "split": split}
            for key, split, day in assigned_splits
        ]
        self.dataset = {"schema_version": 1, "dataset_id": dataset_hash(items), "items": items}
        self.human = self.export("fixture-annotator-a", {
            "train-1": labels_for(),
            "test-1": labels_for("happy", "long", "yes"),
            "test-2": labels_for("fear", "short"),
            "test-3": labels_for(),
        })

    def export(self, alias, labels):
        return {
            "schema_version": 1,
            "dataset_id": self.dataset["dataset_id"],
            "annotator": alias,
            "labels": [{"id": key, **tasks} for key, tasks in labels.items()],
        }

    def test_held_out_metrics_use_only_ids_with_labels_and_predictions(self):
        guesses = {
            "train-1": labels_for(),
            "test-1": labels_for("happy", "long", "yes"),
            "test-2": labels_for("happy", "short", "yes"),
            "test-4": labels_for(),
        }
        result = evaluate(self.dataset, self.human, guesses)
        self.assertEqual(result["status"], "evaluated")
        self.assertEqual(result["split"], "test")
        self.assertEqual(result["n_population"], 4)
        self.assertEqual(result["n_reference"], 3)
        self.assertEqual(result["n_predictions"], 2)
        self.assertAlmostEqual(result["coverage"], 2 / 3)

        emotion, stance, irony = (result["tasks"][task] for task in ("emotion", "stance", "irony"))
        self.assertEqual(emotion["labels"], ["happy", "fear", "angry", "sad", "neutral", "mixed", "unclear"])
        self.assertEqual(emotion["confusion_matrix"], [[1] + [0] * 6] * 2 + [[0] * 7] * 5)
        self.assertEqual(stance["labels"], ["long", "short", "neutral", "mixed", "unclear"])
        self.assertEqual(irony["labels"], ["yes", "no", "unclear"])
        self.assertEqual(irony["confusion_matrix"], [[1, 0, 0], [1, 0, 0], [0, 0, 0]])
        for metrics, accuracy, macro_f1 in ((emotion, 0.5, 2 / 21), (stance, 1, 2 / 5), (irony, 0.5, 2 / 9)):
            self.assertEqual(metrics["n"], 2)
            self.assertEqual(metrics["accuracy"], accuracy)
            self.assertAlmostEqual(metrics["macro_f1"], macro_f1)
        report = json.dumps(result)
        self.assertNotIn("synthetic-text", report)
        self.assertNotIn("fixture-annotator", report)

    def test_no_prediction_overlap_leaves_metrics_unset(self):
        for split, expected_count, coverage in (("test", 3, 0), ("validation", 0, None)):
            with self.subTest(split=split):
                result = evaluate(self.dataset, self.human, {"train-1": labels_for()}, split=split)
                self.assertEqual(result["status"], "insufficient")
                self.assertEqual(result["n_reference"], expected_count)
                self.assertEqual(result["n_predictions"], 0)
                self.assertEqual(result["coverage"], coverage)
                for task in result["tasks"].values():
                    self.assertEqual(task["n"], 0)
                    self.assertIsNone(task["accuracy"])
                    self.assertIsNone(task["macro_f1"])
                    self.assertTrue(all(not any(row) for row in task["confusion_matrix"]))

    def test_invalid_exports_are_rejected_before_filtering_to_the_test_split(self):
        different_dataset = dict(self.human, dataset_id="fixture-obsolete-dataset")
        duplicate_id = dict(self.human, labels=[*self.human["labels"], self.human["labels"][0]])
        unknown_id = self.export("fixture-annotator-a", {"unknown-id": labels_for()})
        unknown_class = self.export("fixture-annotator-a", {"train-1": labels_for("surprise")})
        extra_field = self.export("fixture-annotator-a", {"train-1": {**labels_for(), "text": "private"}})
        invalid_alias = dict(self.human, annotator="fixture@example.invalid")
        for export in (different_dataset, duplicate_id, unknown_id, unknown_class, extra_field, invalid_alias):
            with self.subTest(export=export):
                with self.assertRaises(ValueError):
                    evaluate(self.dataset, export, {})

    def test_invalid_predictions_are_rejected_before_filtering_to_the_test_split(self):
        for predictions in (
            {"unknown-id": labels_for()},
            {"train-1": labels_for(stance="bullish")},
            {"train-1": {"emotion": "happy", "stance": "long"}},
            {"train-1": {**labels_for(), "score": 1}},
        ):
            with self.subTest(predictions=predictions):
                with self.assertRaises(ValueError):
                    evaluate(self.dataset, self.human, predictions)

    def test_dataset_rejects_unverified_changes_shared_groups_and_duplicate_ids(self):
        for change in ({"text": "modified"}, {"group_id": "group-train-1"}, {"id": "train-1"}):
            with self.subTest(change=change):
                edited = deepcopy(self.dataset)
                edited["items"][2].update(change)
                if "text" not in change:
                    edited["dataset_id"] = dataset_hash(edited["items"])
                export = dict(self.human, dataset_id=edited["dataset_id"])
                with self.assertRaises(ValueError):
                    evaluate(edited, export, {})

    def test_agreement_accounts_for_expected_agreement_and_perfect_constant_labels(self):
        first = self.export("fixture-annotator-a", {
            "train-1": labels_for(),
            "test-1": labels_for(stance="long"),
            "test-2": labels_for(stance="long"),
            "test-3": labels_for(stance="short"),
        })
        second = self.export("fixture-annotator-b", {
            "train-1": labels_for("fear"),
            "test-1": labels_for(stance="long"),
            "test-2": labels_for(stance="short"),
            "test-3": labels_for(stance="short"),
            "test-4": labels_for(),
        })
        result = agreement(self.dataset, first, second)
        self.assertEqual(result["status"], "evaluated")
        self.assertEqual(result["n_overlap"], 3)
        stance = result["tasks"]["stance"]
        self.assertAlmostEqual(stance["agreement"], 2 / 3)
        self.assertAlmostEqual(stance["kappa"], 0.4)
        self.assertEqual(result["tasks"]["emotion"], {"n": 3, "agreement": 1.0, "kappa": None})
        self.assertEqual(result["tasks"]["irony"], {"n": 3, "agreement": 1.0, "kappa": None})

    def test_agreement_requires_distinct_aliases_and_overlapping_labels(self):
        same_annotator = self.export("FIXTURE-ANNOTATOR-A", {"test-1": labels_for()})
        with self.assertRaises(ValueError):
            agreement(self.dataset, self.human, same_annotator)

        disjoint = self.export("fixture-annotator-b", {"test-4": labels_for()})
        result = agreement(self.dataset, self.human, disjoint)
        self.assertEqual(result["status"], "insufficient")
        self.assertEqual(result["n_overlap"], 0)
        for task in result["tasks"].values():
            self.assertEqual(task, {"n": 0, "agreement": None, "kappa": None})

    def test_cli_cannot_overwrite_input_files(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            dataset = root / 'dataset.json'
            labels, other = root / 'labels-A.json', root / 'labels-B.json'
            predictions = root / 'predictions.json'
            contents = {
                dataset: json.dumps(self.dataset), labels: json.dumps(self.human),
                other: json.dumps(self.export('fixture-annotator-b', {'test-1': labels_for()})),
                predictions: json.dumps({'test-1': labels_for()}),
            }
            for path, content in contents.items():
                path.write_text(content, encoding='utf-8')
            for mode, extra in [('evaluate', ['--predictions', str(predictions)]),
                                ('agreement', ['--second-labels', str(other)])]:
                for output in (dataset, labels, predictions if mode == 'evaluate' else other):
                    with self.subTest(mode=mode, output=output.name):
                        process = subprocess.run(
                            [sys.executable, '-B', '-X', 'utf8',
                             str(Path(__file__).with_name('annotation_eval.py')), mode,
                             '--dataset', str(dataset), '--labels', str(labels), *extra,
                             '--output', str(output.parent / '.' / output.name)],
                            capture_output=True, text=True, encoding='utf-8', timeout=10,
                        )
                        self.assertNotEqual(process.returncode, 0)
                        self.assertIn('output must differ', process.stderr)
                        for path, original in contents.items():
                            self.assertEqual(path.read_text(encoding='utf-8'), original)

    def test_cli_rejects_duplicate_prediction_ids_in_json(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            dataset, labels = root / "dataset.json", root / "labels.json"
            predictions, output = root / "predictions.json", root / "evaluation.json"
            dataset.write_text(json.dumps(self.dataset), encoding="utf-8")
            labels.write_text(json.dumps(self.human), encoding="utf-8")
            first = json.dumps(labels_for("happy", "long", "yes"))
            second = json.dumps(labels_for("fear", "short"))
            predictions.write_text(f'{{"test-1": {first}, "test-1": {second}}}', encoding="utf-8")
            process = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(Path(__file__).with_name("annotation_eval.py")), "evaluate",
                 "--dataset", str(dataset), "--labels", str(labels), "--predictions", str(predictions),
                 "--output", str(output)],
                capture_output=True, text=True, encoding="utf-8", timeout=10,
            )
            self.assertNotEqual(process.returncode, 0)
            self.assertIn("duplicate", process.stderr.lower())
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
