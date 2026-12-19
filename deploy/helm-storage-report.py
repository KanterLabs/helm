#!/usr/bin/env python3
"""Summarize one private Helm Prometheus scrape and optional prior reports.

Use a fresh metrics file for each invocation. Its modification time records the
sample time. Capture the output beside that scrape to measure future growth.
This command reads only aggregate gauges and file sizes. It performs no network
requests, database changes, compaction or retention operations.
"""
import argparse
import json
import os
from pathlib import Path
import stat


TABLES = {
    'receipts': 'idempotency_keys',
    'events': 'events',
    'notifications': 'notifications',
    'progress': 'task_agent_work_history',
}
DAY = 86400


def backup_bytes(root):
    if root is None:
        return None

    def fail(error):
        raise error

    total = 0
    seen = set()
    try:
        if root.is_symlink() or not root.is_dir():
            return None
        for path, _, names in os.walk(root, onerror=fail, followlinks=False):
            for name in names:
                info = (Path(path) / name).lstat()
                identity = (info.st_dev, info.st_ino)
                if stat.S_ISREG(info.st_mode) and identity not in seen:
                    total += info.st_size
                    seen.add(identity)
    except OSError:
        return None
    return total


def measure(metrics, backups):
    gauges = {}
    with metrics.open(encoding='utf-8') as source:
        timestamp = int(os.fstat(source.fileno()).st_mtime)
        for line in source:
            if line.startswith('helm_database_'):
                columns = line.split()
                if len(columns) >= 2 and columns[1].isascii() and columns[1].isdigit():
                    gauges[columns[0]] = int(columns[1])
    sizes = {group: gauges.get(f'helm_database_table_bytes{{table="{table}"}}')
             for group, table in TABLES.items()}
    sizes['backups'] = backup_bytes(backups)
    count = gauges.get('helm_database_page_count')
    limit = gauges.get('helm_database_max_page_count')
    reusable = gauges.get('helm_database_reusable_pages')
    available = None
    if (gauges.get('helm_database_capacity_known') == 1 and count is not None
            and limit and reusable is not None and 0 <= reusable <= count <= limit):
        available = limit - count + reusable
    return {'sampled_at': timestamp, 'category_bytes': sizes,
            'max_pages': limit if available is not None else None,
            'available_pages': available, 'reusable_pages': reusable if available is not None else None,
            'wal_bytes': gauges.get('helm_database_wal_bytes') if available is not None else None,
            'disk_available_bytes': gauges.get('helm_database_disk_available_bytes')}


def compare(current, files):
    # Ignore duplicate or future observations. Never combine samples from
    # different ceilings or interpolate across missing page measurements.
    previous = {}
    for path in files:
        sample = json.loads(path.read_text(encoding='utf-8'))
        if sample['sampled_at'] < current['sampled_at']:
            previous[sample['sampled_at']] = sample
    samples = [previous[at] for at in sorted(previous)] + [current]
    oldest = samples[0]
    seconds = current['sampled_at'] - oldest['sampled_at']
    growth = {}
    for category, size in current['category_bytes'].items():
        before = oldest['category_bytes'].get(category)
        growth[category] = size - before if seconds and None not in (size, before) else None
    days = None
    if (len(samples) >= 3 and seconds >= 2 * DAY
            and all(s['max_pages'] == current['max_pages'] and s['available_pages'] is not None for s in samples)):
        consumed = oldest['available_pages'] - current['available_pages']
        if consumed > 0:
            days = round(current['available_pages'] * seconds / (DAY * consumed), 2)
    return {**current, 'sample_count': len(samples), 'sample_window_seconds': seconds,
            'growth_bytes': growth, 'estimated_page_days_left': days}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('metrics', type=Path, help='private /metrics scrape captured now')
    parser.add_argument('--backups', type=Path, help='optional local backup directory')
    parser.add_argument('--previous', type=Path, action='append', default=[],
                        help='previous JSON report for this instance, repeatable')
    args = parser.parse_args()
    try:
        report = compare(measure(args.metrics, args.backups), args.previous)
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        parser.error('cannot read the metrics sample or a previous report')
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
