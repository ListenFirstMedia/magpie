#!/usr/bin/env python3
"""ETL UI check (step C): build the Slack text from the case reports.

Usage: python3 bin/etl-ui-summary.py <run_dir> [build_url]
Reads batches/etl-ui-plan.json and <run_dir>/ETL-*-report.md; prints the Slack message.
A case with no report or no ETL_UI_CALL line is listed as "Needs human (no result)", never dropped.
"""
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

CALLS = ['Bug', 'Possible bug', 'Not an issue', 'Needs human']


def read_report(path):
    if not os.path.exists(path):
        return 'Needs human', 'no report (case crashed or timed out)'
    text = open(path, encoding='utf-8', errors='replace').read()
    m = re.search(r'ETL_UI_CALL\s*=\s*(Bug|Possible bug|Not an issue|Needs human)', text, re.I)
    call = next((c for c in CALLS if m and c.lower() == m.group(1).lower()), 'Needs human')
    v = re.search(r'ETL_UI_VALUES\s*=\s*(.+)', text)
    vals = v.group(1).strip().strip('`') if v else 'no values line in report'
    if not m:
        vals = 'no ETL_UI_CALL line; ' + vals
    return call, vals


def pretty(vals):
    parts = dict(p.split(':', 1) for p in vals.split(';') if ':' in p)
    if not parts:
        return vals
    return f"UI {parts.get('ui', '?').strip()} · platform {parts.get('platform', '?').strip()} · {parts.get('note', '').strip()}"


def main():
    run_dir = sys.argv[1] if len(sys.argv) > 1 else '.'
    base = sys.argv[2] if len(sys.argv) > 2 else ''
    plan = json.load(open('batches/etl-ui-plan.json', encoding='utf-8'))
    day = (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).strftime('%-d %b')
    rows, count = [], {c: 0 for c in CALLS}
    for c in plan['cases']:
        call, vals = read_report(os.path.join(run_dir, f"{c['id']}-report.md"))
        count[call] += 1
        ui = c['ui']
        link = f"<{base}artifact/{run_dir}/{c['id']}-report.md|report>" if base else f"{c['id']}-report.md"
        title = re.sub(r'^\[[^\]]*\]\s*', '', c.get('title') or '')
        rows.append(f"[{call}] {title}\n      Account {ui.get('account')} ({ui.get('account_id')}) · {pretty(vals)} · {link}")
    order = {c: i for i, c in enumerate(CALLS)}
    rows.sort(key=lambda r: order[r[1:r.index(']')]])
    skipped = plan['checkable'] - len(plan['cases'])
    unread = plan.get('skipped_unreadable', [])
    out = f"[ETL] *UI check of after-ETL build #{plan['build']}* · {day}\n"
    if not plan['cases']:
        out += 'Nothing to check in the UI (no RED or CHECK post items worth a browser check).\n'
        if unread:
            out += f"Not UI-checked ({len(unread)}): growth where the platform number cannot be read.\n"
    else:
        out += f"Checked {len(plan['cases'])} item(s)" + (f", {skipped} not checked (cap)" if skipped > 0 else '') + '\n'
        out += '  ·  '.join(f'{c} {count[c]}' for c in CALLS) + '\n\n'
        out += '\n'.join(f'{i}. {r}' for i, r in enumerate(rows, 1)) + '\n'
        if unread:
            out += f"\nNot UI-checked ({len(unread)}): growth where the platform number cannot be read, so the UI check could only say Needs human.\n"
        out += '\n_Bug = UI and platform confirm the ETL problem. Not an issue = platform agrees with the new number. Needs human = could not decide (often X blocks logged-out reads)._'
    print(out)


if __name__ == '__main__':
    main()
