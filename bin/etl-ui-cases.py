#!/usr/bin/env python3
"""ETL UI check (step C): turn the after-ETL verdicts.json into Magpie case files.

Usage: python3 bin/etl-ui-cases.py <verdicts.json> [max_items]
Writes cases/ETL-<build>-<n>.md and batches/etl-ui.txt, prints the case IDs.
Only RED/CHECK items with a `ui` block are used (feed alerts have none: they are a CS task).
Every case is READ-ONLY and names the account (name + id) and brand (name + id) to use.
"""
import json
import re
import os
import sys
from datetime import date, timedelta

PUBLIC = {  # metrics a logged-out visitor can see on the platform (others: compare UI only)
    'facebook': ('reactions', 'comments', 'reshares', 'shares'),
    'instagram': ('likes', 'reactions', 'comments'),
    'tiktok': ('likes', 'reactions', 'comments', 'shares', 'reshares', 'bookmarks', 'saves', 'responses', 'engagement'),  # views: scraped and rounded, not shown on tiktok.com; engagements = likes + comments + shares
    'youtube': ('views', 'video_views', 'likes', 'reactions', 'comments'),
    'linkedin': ('reactions', 'comments'),
    'twitter': (),  # x.com gives logged-out automation a 403 (skill brand-content-native-post-check)
}

RULES = {
    'decrease': """The ETL value went DOWN ({before} -> {after}).
- Platform still about {before} or more, and the UI shows about {after}: `Bug` (ETL lost data). Verdict FAIL.
- Platform about {after} (within 10%): `Not an issue` (the platform count really dropped). Verdict PASS.
- UI shows about {before} while the API gave {after}: `Possible bug` (API and UI disagree). Verdict FAIL.
- Platform not readable: `Needs human`, still record the UI value. Verdict BLOCKED.""",
    'increase': """The ETL value went UP a lot on an older post ({before} -> {after}).
- Platform about {after} or more (at least 85% of it): `Not an issue` (real growth). Verdict PASS.
- Platform near {before} (within 15%): `Bug` (ETL inflated the number). Verdict FAIL.
- In between, or platform not readable: `Needs human`. Verdict BLOCKED.""",
    'missing_after': """The value disappeared after ETL (before: {before}).
- UI shows blank, dash or 0 for this metric: `Bug`. Verdict FAIL.
- UI shows a number: `Possible bug` (the API lost it, the UI did not). Verdict FAIL.""",
    'post_gone': """The post was in the before-ETL data and is missing after ETL.
- Post not found in Brand Content AND the post is still live on the platform: `Bug` (ETL lost the post). Verdict FAIL.
- Post deleted or unavailable on the platform: `Not an issue`. Verdict PASS.
- Post IS listed in Brand Content: note the total post count for the date range (the "Posts (N)" heading) and the post's position.
  - If the total is over 200: `Not an issue`. The ETL test reads one API page of 200 posts, so a listed post past that page only moved down the list (page edge). Verdict PASS. Note: "page edge: rank <position> of <total>, API page holds 200".
  - If the total is 200 or less: `Possible bug` (only the API lost it). Verdict FAIL.
- Cannot tell (platform blocked): `Needs human`. Verdict BLOCKED.""",
}
RULES['native_growth'] = RULES['increase']


def plain(t):
    """Slack <url|text> links -> 'text (url)' so the case file reads cleanly."""
    return re.sub(r'<([^|>]+)\|([^>]+)>', r'\2 (\1)', str(t or ''))


def window(ui, today):
    if ui.get('post_date'):
        d = date.fromisoformat(ui['post_date'])
        return d - timedelta(days=1), min(d + timedelta(days=1), today - timedelta(days=1))
    return today - timedelta(days=10), today - timedelta(days=4)  # same window the ETL tests use


def native_ok(ui):
    key = (ui.get('metric_key') or '').lower()
    allowed = PUBLIC.get(ui.get('channel_key') or '', ())
    if ui.get('check') == 'post_gone':
        return ui.get('channel_key') != 'twitter'
    return any(a in key for a in allowed) and not any(x in key for x in ('paid', 'unclassified', 'impressions', 'reach'))


# ETL case -> data set to pick in Brand Content (exact names from the Data Set dropdown, 2 Dec)
DATASETS = {
    '30900': 'Facebook Only: Reactions',
    '30901': 'Facebook Only: Completed Video Views',
    '30904': 'Facebook Engagements Beta',
    '39403': 'Instagram Only: Insights',
    '39405': 'Instagram Only: Action Types',
    '39406': 'Instagram Engagements Beta',
    '34370': 'Reels',
}


def dataset(ui):
    return next((DATASETS[c] for c in (ui.get('cases') or []) if c in DATASETS), None)


AUTH_RE = re.compile(r'post_insight|authorized|paid|impressions|reach|saves|watch_time|plays', re.I)


def case_md(cid, build, n_item, item, today):
    ui = item['ui']
    start, end = window(ui, today)
    check = ui.get('check') or 'increase'
    rule = RULES.get(check, RULES['increase']).format(before=ui.get('before'), after=ui.get('after'))
    metric = ui.get('metric') or 'the metric'
    post = ui.get('post_id') or '?'
    link = ui.get('link') or ''
    cases = ', '.join(ui.get('cases') or [])
    native = native_ok(ui)
    view_step = ('\n   This metric comes from authorized (insights) data: set the View toggle to **Authorized data** before searching.'
                 if AUTH_RE.search(ui.get('metric_key') or '') or (ui.get('cases') or [''])[0] in ('39403', '39405', '39406') else '')
    ds = dataset(ui)
    ds_step = (f'\n   Pick the data set "{ds}" in the "Data Set" dropdown under the tabs (this metric is only in that data set) and Apply again.'
               if ds else '')
    key = (ui.get('metric_key') or '').lower()
    sum_note = (" TikTok does not show engagements as one number: read likes, comments and shares under the video and add them up; "
                "that sum is the platform value (write the three numbers in the note)."
                if ui.get('channel_key') == 'tiktok' and ('responses' in key or 'engagement' in key) else '')
    native_step = (
        f"7. Open the native post: click the post image (skill brand-content-native-post-check step 5); "
        f"if that fails open {link or 'the Type link href'} directly. Logged out, read {metric}.{sum_note}"
        if native else
        "7. Do NOT open the platform: this metric is not public there (or the platform blocks automation). "
        "Decide from the UI value alone; if that is not enough, the call is `Needs human`."
    )
    return f"""# {cid} - ETL UI check: {ui.get('channel')} {ui.get('brand')} {metric}, post {post}

- **Source:** after-ETL build #{build} (Jenkins job qa-after-etl-tests), ETL cases {cases}
- **Type:** Data Test, READ-ONLY (docs/PROMPT.md DATA TEST SETS rules apply: never create, save or edit anything)
- **Data set:** {ds or 'default'}
- **ETL finding:** {plain(item.get('title'))}
- **ETL note:** {plain(item.get('detail'))}
- **Item:** {n_item} of build {build}, verdict before UI check: {item.get('verdict')}, nights seen: {item.get('nights')}

## Preconditions
- Log in on DEV with config/.env (docs/env.md).
- Switch account to "{ui.get('account')}" (account_id {ui.get('account_id')}) with skills/switch-account/SKILL.md.
  Verify the URL shows account_id={ui.get('account_id')}. Accounts own brand permissions: never use another account.

## Steps
1. Hover Brand in the top nav and click Content.
2. Pick brand "{ui.get('brand')}" from the brand typeahead Results (Rule 1). Verify the URL shows brand_id={ui.get('brand_id')}.
3. Set the absolute date range {start.isoformat()} to {end.isoformat()} (skill brand-content-native-post-check step 2).
4. Enable the {ui.get('channel')} channel only (`.channel-ghost.{ui.get('channel_key')}`) and click Apply.{ds_step}{view_step}
5. Find the post whose link contains `{post}` (switch to Table View if the grid is long; skill brand-content-table-view). If it is not listed, switch the View toggle (Authorized data / Public data) and search again; call it "not listed" only when it is missing in both.
6. Read {metric} for that post as shown in the UI (the LFM UI value), in Table View if the card does not show it. If it shows \"–\" or blank, switch the View toggle (Authorized data / Public data), read it again, and record which view gave the number. Screenshot the row.
{native_step}

## Assertions
- A1 (step 2): account_id={ui.get('account_id')} and brand_id={ui.get('brand_id')} in the URL.
- A2 (step 5): record whether post {post} is listed.
- A3 (step 6): record the LFM UI value of {metric}.
- A4 (step 7): record the platform value, or why it could not be read.

## How to decide
{rule}

## Report: three REQUIRED lines, exact format
```
Verdict: PASS | FAIL | BLOCKED
ETL_UI_CALL=Bug | Possible bug | Not an issue | Needs human
ETL_UI_VALUES=ui:<number, blank or not listed>;platform:<number or not read>;note:<one short sentence>
```
The `Verdict:` line must be the first line in the report that contains "Verdict:", "Result:" or "Status:".

## Open linked bugs (as of {today.isoformat()})
None. Generated ETL UI check, not a Jira case.

## Notes
- ETL numbers come from the LF API with a 4-day lag; the UI may show slightly newer numbers. Small gaps (under 10%) are normal.
- Skills: switch-account, brand-content-native-post-check, brand-content-table-view.
"""


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    data = json.load(open(sys.argv[1], encoding='utf-8'))
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else 6
    build = str(data.get('build', 'x'))
    today = date.today()
    items = [i for i in data.get('items', []) if isinstance(i.get('ui'), dict) and i['ui'].get('account_id')]
    # Cost: a growth item whose platform number cannot be read (X, insights-only metrics, LinkedIn video ...)
    # can only end as "Needs human", so it is not worth a Claude session. Drops, missing values and gone
    # posts are always checked: the UI alone answers "is it still there / what does the user see".
    def worth(i):
        u = i['ui']
        return u.get('check') not in ('increase', 'native_growth') or native_ok(u)
    # Brand Insights day checks (Brand Reputation Index, check 'days_missing') have no post to open: the browser
    # session in build 1591 could only answer "Needs human". Listed in Slack as not UI-checked, never dropped.
    no_post = [i for i in items if i['ui'].get('check') == 'days_missing']
    items = [i for i in items if i['ui'].get('check') != 'days_missing']
    unreadable = [i for i in items if not worth(i)]
    items = [i for i in items if worth(i)]
    # possible bugs first, then by size of change
    items.sort(key=lambda i: (i.get('verdict') != 'Possible bug', -abs(float(i['ui'].get('change_pct') or 0))))
    os.makedirs('cases', exist_ok=True)
    os.makedirs('batches', exist_ok=True)
    ids, plan = [], []
    for n, item in enumerate(items[:limit], 1):
        cid = f'ETL-{build}-{n}'
        with open(f'cases/{cid}.md', 'w', encoding='utf-8') as f:
            f.write(case_md(cid, build, n, item, today))
        ids.append(cid)
        plan.append({'id': cid, 'title': item.get('title'), 'verdict': item.get('verdict'), 'ui': item['ui']})
    with open('batches/etl-ui.txt', 'w', encoding='utf-8') as f:
        f.write('# generated by bin/etl-ui-cases.py\n' + ''.join(i + '\n' for i in ids))
    with open('batches/etl-ui-plan.json', 'w', encoding='utf-8') as f:
        json.dump({'build': build, 'date': data.get('date'), 'total_items': len(data.get('items', [])),
                   'checkable': len(items), 'limit': limit, 'cases': plan,
                   'skipped_unreadable': [{'title': i.get('title'), 'ui': i['ui']} for i in unreadable],
                   'skipped_no_post': [{'title': i.get('title'), 'ui': i['ui']} for i in no_post]}, f, indent=2)
    print(' '.join(ids))


if __name__ == '__main__':
    main()
