#!/usr/bin/env python3
"""ETL UI check (step C): turn the after-ETL verdicts.json into Magpie case files.

Usage: python3 bin/etl-ui-cases.py <verdicts.json> [max_items]
Writes cases/ETL-<build>-<n>.md and batches/etl-ui.txt, prints the case IDs.
Also reads collection_check.json next to verdicts.json (or COLLECTION_JSON) and adds up to STOPPED_LIMIT
(default 4) "Posts stopped" items on Instagram, Facebook, TikTok and Threads, busiest brand first: the browser
compares the newest native post with LF's last post, so the item arrives as bug, late data or brand quiet.
Only RED/CHECK items with a `ui` block are used (feed alerts have none: they are a CS task).
Every case is READ-ONLY and names the account (name + id) and brand (name + id) to use.
"""
import json
import re
import os
import sys
from datetime import date, datetime, timedelta, timezone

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


# A case can test several metrics; pick its data set only when the metric is the one that lives there.
# Build 1611: UCLA (127756) video_views_organic came with case 30901, the session opened "Completed Video Views"
# and read Organic Completed Views (47) instead of organic video views (937 -> 620).
DATASET_NEEDS = {'30900': 'reaction', '30901': 'complet'}


def dataset(ui):
    key = (ui.get('metric_key') or '').lower()
    return next((DATASETS[c] for c in (ui.get('cases') or [])
                 if c in DATASETS and DATASET_NEEDS.get(c, '') in key), None)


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


# Posts stopped (collection check): channels with no free public feed. YouTube and Pinterest are answered in
# the collection check itself (bin/native_check.rb); X blocks logged-out reads, so it stays manual.
# Facebook and Instagram show a login wall to a logged-out browser (build 1611: both native checks ended as
# Needs human), so they are listed for a person with the profile link instead of spending a session.
STOPPED_CHANNELS = ('tiktok', 'threads')
BY_HAND_CHANNELS = ('instagram', 'facebook')
CHANNEL_NAME = {'instagram': 'Instagram', 'facebook': 'Facebook', 'tiktok': 'TikTok', 'threads': 'Threads'}


def data_date(today):
    """Last date LF shows: today-1 after 6 PM IST (the job runs at 8:30 PM), else today-2. ETL_DATA_DATE overrides."""
    if os.environ.get('ETL_DATA_DATE'):
        return date.fromisoformat(os.environ['ETL_DATA_DATE'])
    ist = datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)
    return today - timedelta(days=1 if ist.hour >= 18 else 2)


def stopped_items(verdicts_path):
    """Posts stopped rows from tonight's collection check, as plan items with a ui block (check posts_stopped)."""
    path = os.environ.get('COLLECTION_JSON') or os.path.join(os.path.dirname(os.path.abspath(verdicts_path)), 'collection_check.json')
    if not os.path.exists(path):
        return [], 'collection_check.json not found, so no Posts stopped items tonight'
    rows = json.load(open(path, encoding='utf-8')).get('rows', [])
    out = []
    for r in rows:
        if r.get('status') != 'posts_stopped' or r.get('channel') not in STOPPED_CHANNELS + BY_HAND_CHANNELS or not r.get('last_post'):
            continue
        if r.get('known'):  # open bug in known_issues.yml (collection check batch 61): no browser session needed
            continue
        ch = r['channel']
        out.append({
            'title': f"{CHANNEL_NAME[ch]} posts stopped: {r.get('brand')}, last post in LF {r['last_post']}",
            'detail': r.get('reason') or '',
            'verdict': 'Posts stopped',
            'nights': r.get('nights') or 1,
            'posts_30d': float(r.get('posts_30d') or 0),
            'ui': {'check': 'posts_stopped', 'channel': CHANNEL_NAME[ch], 'channel_key': ch,
                   'account': r.get('account_name') or r.get('account'), 'account_id': r.get('account_id'),
                   'brand': r.get('brand'), 'brand_id': r.get('brand_id'), 'last_post': r['last_post'],
                   'days_since_post': r.get('days_since_post'), 'posts_30d': r.get('posts_30d'),
                   'profile': r.get('author_link') or ''},
        })
    out = [i for i in out if i['ui']['account_id']]
    out.sort(key=lambda i: -i['posts_30d'])  # busiest brand first: a stop there is the least likely to be a quiet brand
    return out, None


def stopped_md(cid, build, n_item, item, today):
    ui = item['ui']
    last = date.fromisoformat(ui['last_post'])
    dd = data_date(today)
    profile = ui.get('profile')
    open_step = (f"Open the native profile {profile} in a new tab, logged out."
                 if profile else
                 "Open any post of this brand from the grid in step 4 (click the post image), then click the account "
                 "name on the platform to reach the profile. Logged out.")
    return f"""# {cid} - ETL native check: {ui['channel']} {ui['brand']} posts stopped, last post in LF {ui['last_post']}

- **Source:** collection check of after-ETL build #{build} (Jenkins job qa-after-etl-tests)
- **Type:** Data Test, READ-ONLY (docs/PROMPT.md DATA TEST SETS rules apply: never create, save or edit anything)
- **ETL finding:** {plain(item.get('title'))}
- **ETL note:** {plain(item.get('detail'))}
- **Brand posts per 30 days (LF):** {ui.get('posts_30d')}, days since last post: {ui.get('days_since_post')}
- **LF data date tonight:** {dd.isoformat()} (the UI shows posts up to this date; later posts are not in LF yet)

## Preconditions
- Log in on DEV with config/.env (docs/env.md).
- Switch account to "{ui['account']}" (account_id {ui['account_id']}) with skills/switch-account/SKILL.md.
  Verify the URL shows account_id={ui['account_id']}. Accounts own brand permissions: never use another account.

## Steps
1. Hover Brand in the top nav and click Content.
2. Pick brand "{ui['brand']}" from the brand typeahead Results (Rule 1). Verify the URL shows brand_id={ui['brand_id']}.
3. Set the absolute date range {(dd - timedelta(days=30)).isoformat()} to {dd.isoformat()} (skill brand-content-native-post-check step 2).
4. Enable the {ui['channel']} channel only (`.channel-ghost.{ui['channel_key']}`) and click Apply. Sort by date, newest first
   (Table View if needed; skill brand-content-table-view). Record the newest post date in LF. Screenshot it.
5. {open_step}
6. Read the dates of the 3 newest posts on the profile. Skip pinned posts (pin icon or "Pinned" label: they can be old).
   Open a post if the grid shows no date. Record the newest date. Screenshot the profile.
   If a login wall, captcha or "content unavailable" blocks the profile, stop: the call is `Needs human`.

## Assertions
- A1 (step 2): account_id={ui['account_id']} and brand_id={ui['brand_id']} in the URL.
- A2 (step 4): newest post date in LF for {ui['channel']} (expected about {ui['last_post']}).
- A3 (step 6): newest native post date (not pinned), or why it could not be read.

## How to decide
Use the newest LF date from step 4 (call it L) and the newest native date from step 6 (call it N). Data date D = {dd.isoformat()}.
Treat N up to 1 day after L as the same day (time zones: LF uses PST).
- N is on or before L + 1 day: `Not an issue`, brand quiet (the brand stopped posting). Verdict PASS. Note: "brand quiet".
- A native post (not pinned) dated after L + 1 day AND before D: `Bug`, LF is missing posts that are live on the platform. Verdict FAIL.
  Note the native post date and link.
- Every native post newer than L + 1 day is on or after D ({dd.isoformat()}): `Not an issue`, late data (posts on the data date can still be arriving). Verdict PASS. Note: "late data".
- Profile not readable: `Needs human`. Verdict BLOCKED.

## Report: three REQUIRED lines, exact format
```
Verdict: PASS | FAIL | BLOCKED
ETL_UI_CALL=Bug | Not an issue | Needs human
ETL_UI_VALUES=ui:<newest LF post date YYYY-MM-DD>;platform:<newest native post date YYYY-MM-DD or not read>;note:<brand quiet | late data | LF missing posts since YYYY-MM-DD | why not read>
```
The `Verdict:` line must be the first line in the report that contains "Verdict:", "Result:" or "Status:".

## Open linked bugs (as of {today.isoformat()})
None. Generated ETL native check, not a Jira case. Known open bugs are already left out by the collection check.

## Notes
- Item {n_item} of build {build}. Never log in to the social platform; read only what a logged-out visitor sees.
- Skills: switch-account, brand-content-native-post-check, brand-content-table-view, tiktok-native-vs-ui-check (TikTok).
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
    # Posts stopped items from the collection check: their own cap, so they never push out a RED/CHECK item
    stopped, stopped_note = stopped_items(sys.argv[1])
    stopped_limit = int(os.environ.get('STOPPED_LIMIT') or 4)
    by_hand = [i for i in stopped if i['ui']['channel_key'] in BY_HAND_CHANNELS]
    stopped = [i for i in stopped if i['ui']['channel_key'] not in BY_HAND_CHANNELS]
    for k, item in enumerate(stopped[:stopped_limit], len(ids) + 1):
        cid = f'ETL-{build}-{k}'
        with open(f'cases/{cid}.md', 'w', encoding='utf-8') as f:
            f.write(stopped_md(cid, build, k, item, today))
        ids.append(cid)
        plan.append({'id': cid, 'title': item.get('title'), 'verdict': item.get('verdict'), 'ui': item['ui']})
    with open('batches/etl-ui.txt', 'w', encoding='utf-8') as f:
        f.write('# generated by bin/etl-ui-cases.py\n' + ''.join(i + '\n' for i in ids))
    with open('batches/etl-ui-plan.json', 'w', encoding='utf-8') as f:
        json.dump({'build': build, 'date': data.get('date'), 'total_items': len(data.get('items', [])),
                   'checkable': len(items), 'limit': limit, 'cases': plan,
                   'stopped_total': len(stopped), 'stopped_limit': stopped_limit, 'stopped_note': stopped_note,
                   'stopped_by_hand': [{'title': i['title'], 'ui': i['ui']} for i in by_hand],
                   'skipped_unreadable': [{'title': i.get('title'), 'ui': i['ui']} for i in unreadable],
                   'skipped_no_post': [{'title': i.get('title'), 'ui': i['ui']} for i in no_post]}, f, indent=2)
    print(' '.join(ids))


if __name__ == '__main__':
    main()
