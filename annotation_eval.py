"""Offline evaluation against separately supplied human labels. No model calls."""
import argparse
import json
import math
import re
from pathlib import Path

from daily_common import ROOT, atomic_write

CLASSES = {
    'emotion': ('happy', 'fear', 'angry', 'sad', 'neutral', 'mixed', 'unclear'),
    'stance': ('long', 'short', 'neutral', 'mixed', 'unclear'),
    'irony': ('yes', 'no', 'unclear'),
}
SPLITS = ('train', 'validation', 'test')


def validate_dataset(dataset):
    from annotation_workbench import dataset_hash
    if not isinstance(dataset, dict) or dataset.get('schema_version') != 1:
        raise ValueError('unsupported dataset schema')
    items = dataset.get('items')
    if not isinstance(items, list) or dataset.get('dataset_id') != dataset_hash(items):
        raise ValueError('dataset integrity mismatch')
    known, groups = {}, {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('invalid dataset item')
        if any(not isinstance(item.get(k), str) or not item[k] for k in ('id', 'group_id', 'text', 'day')):
            raise ValueError('missing item fields')
        if item['id'] in known or item.get('split') not in SPLITS:
            raise ValueError('duplicate id or invalid split')
        if item['group_id'] in groups and groups[item['group_id']] != item['split']:
            raise ValueError('group crosses splits')
        known[item['id']] = item
        groups[item['group_id']] = item['split']
    return known


def _tasks(row):
    if not isinstance(row, dict):
        raise ValueError('invalid label row')
    for task, classes in CLASSES.items():
        if row.get(task) not in classes:
            raise ValueError('unknown or missing label')
    return {task: row[task] for task in CLASSES}


def _labels(dataset, export, known):
    if not isinstance(export, dict) or export.get('schema_version') != 1:
        raise ValueError('unsupported labels schema')
    if export.get('dataset_id') != dataset['dataset_id']:
        raise ValueError('labels dataset mismatch')
    if not isinstance(export.get('annotator'), str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,32}', export['annotator']):
        raise ValueError('annotator alias required')
    rows = export.get('labels')
    if not isinstance(rows, list):
        raise ValueError('labels must be a list')
    result = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {'id', *CLASSES}:
            raise ValueError('invalid label fields')
        key = row.get('id')
        if not isinstance(key, str) or key not in known or key in result:
            raise ValueError('unknown or duplicate label id')
        result[key] = _tasks(row)
    return result


def _predictions(predictions, known):
    if not isinstance(predictions, dict):
        raise ValueError('predictions must map ids to task labels')
    result = {}
    for key, row in predictions.items():
        if key not in known or not isinstance(row, dict) or set(row) != set(CLASSES):
            raise ValueError('unknown id or invalid prediction fields')
        result[key] = _tasks(row)
    return result


def _matrix(pairs, classes):
    matrix = [[0 for _ in classes] for _ in classes]
    index = {label: i for i, label in enumerate(classes)}
    for actual, predicted in pairs:
        matrix[index[actual]][index[predicted]] += 1
    return matrix


def _metrics(pairs, classes):
    matrix = _matrix(pairs, classes)
    n = len(pairs)
    result = {'n': n, 'labels': list(classes), 'confusion_matrix': matrix,
              'accuracy': None, 'macro_f1': None}
    if n:
        f1s = []
        for i in range(len(classes)):
            tp = matrix[i][i]
            denominator = sum(matrix[i]) + sum(row[i] for row in matrix)
            f1s.append(2 * tp / denominator if denominator else 0.0)
        result.update(accuracy=sum(matrix[i][i] for i in range(len(classes))) / n,
                      macro_f1=sum(f1s) / len(classes))
    return result


def evaluate(dataset, labels, predictions, split='test'):
    if split not in SPLITS:
        raise ValueError('unknown split')
    known = validate_dataset(dataset)
    truth = _labels(dataset, labels, known)
    guesses = _predictions(predictions, known)
    reference = {key for key in truth if known[key]['split'] == split}
    matched = sorted(reference & guesses.keys())
    return {
        'schema_version': 1, 'dataset_id': dataset['dataset_id'],
        'status': 'evaluated' if matched else 'insufficient', 'split': split,
        'n_population': sum(item['split'] == split for item in known.values()),
        'n_reference': len(reference), 'n_predictions': len(matched),
        'coverage': len(matched) / len(reference) if reference else None,
        'tasks': {task: _metrics([(truth[key][task], guesses[key][task]) for key in matched], classes)
                  for task, classes in CLASSES.items()},
        'limitations': ['User-supplied labels; human provenance is not verified by this tool.',
                       'Macro F1 includes every fixed class; absent classes have F1 zero.',
                       'Partial coverage can bias metrics; compare identical held-out ids.',
                       'No training, threshold selection or financial performance is evaluated.'],
    }


def agreement(dataset, first, second, split='test'):
    if split not in SPLITS:
        raise ValueError('unknown split')
    known = validate_dataset(dataset)
    a, b = _labels(dataset, first, known), _labels(dataset, second, known)
    if first['annotator'].strip().casefold() == second['annotator'].strip().casefold():
        raise ValueError('independent annotator aliases required')
    keys = sorted(key for key in a.keys() & b.keys() if known[key]['split'] == split)
    tasks = {}
    for task, classes in CLASSES.items():
        matrix = _matrix([(a[key][task], b[key][task]) for key in keys], classes)
        n = len(keys)
        observed = sum(matrix[i][i] for i in range(len(classes))) / n if n else None
        expected = (sum(sum(matrix[i]) * sum(row[i] for row in matrix)
                        for i in range(len(classes))) / n ** 2) if n else None
        kappa = ((observed - expected) / (1 - expected)
                 if expected is not None and not math.isclose(expected, 1.0) else None)
        tasks[task] = {'n': n, 'agreement': observed, 'kappa': kappa}
    return {'schema_version': 1, 'dataset_id': dataset['dataset_id'], 'split': split,
            'status': 'evaluated' if keys else 'insufficient', 'n_overlap': len(keys),
            'tasks': tasks,
            'limitations': ['Different aliases do not establish independent human raters.',
                            'Agreement does not establish correctness or model accuracy.']}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def load_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'), object_pairs_hook=_unique_object)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('evaluate', 'agreement'))
    parser.add_argument('--dataset', type=Path, default=ROOT / 'watch_cache/annotations/dataset.json')
    parser.add_argument('--labels', type=Path, required=True)
    parser.add_argument('--predictions', type=Path)
    parser.add_argument('--second-labels', type=Path)
    parser.add_argument('--split', choices=SPLITS, default='test')
    parser.add_argument('--output', type=Path, default=ROOT / 'watch_cache/annotations/evaluation.json')
    args = parser.parse_args()
    inputs = (args.dataset, args.labels, args.predictions, args.second_labels)
    if args.output.resolve() in {path.resolve() for path in inputs if path is not None}:
        parser.error('--output must differ from every input file')
    load = load_json
    if args.mode == 'evaluate':
        if args.predictions is None:
            parser.error('--predictions required for evaluate')
        report = evaluate(load(args.dataset), load(args.labels), load(args.predictions), args.split)
    else:
        if args.second_labels is None:
            parser.error('--second-labels required for agreement')
        report = agreement(load(args.dataset), load(args.labels), load(args.second_labels), args.split)
    atomic_write(args.output, json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'status': report['status'], 'split': report['split'],
                      'count': report.get('n_predictions', report.get('n_overlap'))}))


if __name__ == '__main__':
    main()
