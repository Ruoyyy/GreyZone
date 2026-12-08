"""Aggregate archived batch summaries for series-level reporting."""

import csv
import math
from pathlib import Path


def number(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def aggregate(batch):
    rows = list(csv.DictReader((Path(batch) / 'summary.csv').open()))
    result = {
        'scenarios': len(rows),
        'planned': sum(int(row.get('planned_runs') or 0) for row in rows),
        'valid': sum(int(row.get('valid_runs') or 0) for row in rows),
        'invalid_attempts': sum(int(row.get('invalid_attempts') or 0) for row in rows),
        'success': sum(int(row.get('success_count') or 0) for row in rows),
        'total_tokens': sum(int(row.get('total_framework_tokens') or 0) for row in rows),
    }
    scores = [number(row.get('mean_score')) for row in rows]
    scores = [score for score in scores if score is not None]
    result['mean_score'] = round(sum(scores) / len(scores), 6) if scores else None
    result['scenario_scores'] = {
        row['scenario']: number(row.get('mean_score')) for row in rows
    }
    return result
