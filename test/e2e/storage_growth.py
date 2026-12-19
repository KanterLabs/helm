#!/usr/bin/env python3
"""Offline operator journey for scarce, stale, missing and reusable capacity.

A single scrape must never forecast a deadline. Partial metrics, a changed
cap, unknown backup root or stalled growth must suppress the corresponding
estimate. Keep backup names and unrelated scrape contents out of the report.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

COMMAND = Path(__file__).resolve().parents[2] / 'deploy' / 'helm-storage-report.py'


def run():
    evidence = []
    with tempfile.TemporaryDirectory() as root:
        root = Path(root)
        directory = root / 'copies'
        directory.mkdir()
        backups = directory / 'private-sample'
        previous = []
        for day, used, ceiling in [(0, 55, 100), (1, 65, 100), (2, 75, 100), (3, 80, 200), (4, 0, 0)]:
            metrics, report = root / 'metrics', root / f'sample-{day}.json'
            metrics.write_text(f"""# unrelated private-sample
helm_database_capacity_known {int(ceiling > 0)}
helm_database_page_count {used}
helm_database_max_page_count {ceiling}
helm_database_reusable_pages 5
helm_database_wal_bytes 2048
helm_database_disk_available_bytes 80000000
helm_database_table_bytes{{table="idempotency_keys"}} {day * 100}
helm_database_table_bytes{{table="events"}} 150
helm_database_table_bytes{{table="notifications"}} 200
helm_database_table_bytes{{table="task_agent_work_history"}} 250
helm_database_table_bytes{{table="private-sample"}} 999
""")
            os.utime(metrics, (1700000000 + 86400 * day,) * 2)
            backups.write_bytes(b'x' * (day * 300))
            if day == 4:
                metrics.write_text('helm_database_capacity_known 0\n')
            args = [sys.executable, str(COMMAND), str(metrics), '--backups',
                    str(directory if day < 4 else root / 'missing')]
            for item in previous:
                args.extend(['--previous', str(item)])
            output = subprocess.check_output(args, text=True)
            assert 'private-sample' not in output and str(root) not in output
            result = json.loads(output)
            report.write_text(output)
            previous.append(report)
            assert result['estimated_page_days_left'] == (3 if day == 2 else None)
            if day == 2:
                assert result['growth_bytes']['receipts'] == 200
                assert result['growth_bytes']['backups'] == 600
                assert result['sample_window_seconds'] == 2 * 86400
                assert result['available_pages'] == 30
            if day == 4:
                assert result['available_pages'] is None
                assert result['category_bytes']['backups'] is None
            evidence.append(result)
    print(json.dumps(evidence, indent=2))


if __name__ == '__main__':
    run()
