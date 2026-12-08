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


ICON = {'Bug': ':red_circle:', 'Possible bug': ':large_orange_circle:', 'Not an issue': ':white_check_mark:',
        'Needs human': ':bust_in_silhouette:'}


def num(v):
    """6804 -> 6,804; anything that is not a plain number is kept as it is."""
    t = v.strip()
    try:
        f = float(t.replace(',', ''))
    except ValueError:
        return t
    return f'{f:,.0f}' if abs(f) >= 10 or f == int(f) else f'{f:g}'


def pretty(vals):
    parts = {k.strip().lower(): v for k, v in (p.split(':', 1) for p in vals.split(';') if ':' in p)}
    if not parts:
        return vals, ''
    ui = num(parts.get('ui', '?'))
    plat = num(parts.get('platform', '?'))
    return f"UI shows *{ui}* · platform *{plat}*", parts.get('note', '').strip()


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
        link = f"<{base}artifact/{run_dir}/{c['id']}-report.md|full report>" if base else f"{c['id']}-report.md"
        title = re.sub(r'^\[[^\]]*\]\s*', '', c.get('title') or '')
        seen, note = pretty(vals)
        post = f" · <{ui['link']}|open post>" if ui.get('link') else ''
        text = (f"{ICON[call]} *[{call}]* {title}\n"
                f"      account {ui.get('account')} ({ui.get('account_id')}) · brand {ui.get('brand')} ({ui.get('brand_id')}) · {seen}{post}\n")
        if note:
            text += f"      _{note}_\n"
        text += f"      {link}"
        rows.append((CALLS.index(call), text))
    rows.sort(key=lambda r: r[0])
    unread = plan.get('skipped_unreadable', [])
    no_post = plan.get('skipped_no_post', [])
    capped = plan['checkable'] - len(plan['cases'])
    out = f":desktop_computer: [ETL] *UI check of after-ETL build #{plan['build']}* · {day}\n"
    total = len(plan['cases']) + capped + len(unread) + len(no_post)
    out += (f"Sent {total} RED/CHECK item(s): *{len(plan['cases'])} checked in the browser*"
            + (f" · {capped} over tonight's limit of {plan.get('limit', len(plan['cases']))}" if capped > 0 else '')
            + (f" · {len(unread)} skipped (platform number cannot be read)" if unread else '')
            + (f" · {len(no_post)} skipped (Brand Insights day check, no post to open)" if no_post else '') + '\n')
    if not plan['cases']:
        out += 'Nothing was worth a browser check tonight.\n'
    else:
        out += '  ·  '.join(f'{ICON[c]} {c} {count[c]}' for c in CALLS) + '\n\n'
        out += '\n'.join(f'{i}. {r[1]}' for i, r in enumerate(rows, 1)) + '\n'
    if unread or no_post:
        out += '\n_Not checked in the browser: see the RED/CHECK items in the after-ETL post above._\n'
    out += ('\n_Bug = UI and platform confirm the ETL problem · Not an issue = platform agrees with the new number · '
            'Needs human = could not decide (often X blocks logged-out reads, or the case forbids opening the platform)._')
    print(out)


if __name__ == '__main__':
    main()
