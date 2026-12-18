#!/usr/bin/env python3
"""Create an Xray Cloud Test Execution from a magpie run and import per-case results.

Reads results/<date>/summary.json, authenticates to Xray Cloud with client id/secret,
POSTs an import/execution payload (one entry per case), and prints the created execution
key (e.g. QA-123456) to STDOUT. All diagnostics go to STDERR so the caller can capture
the key cleanly:  XRAY_KEY=$(bin/xray_report.py results/2026-07-21/summary.json)

Env:
  XRAY_CLIENT_ID, XRAY_CLIENT_SECRET   (required)  Xray Cloud API key pair
  XRAY_BASE   (optional)  default https://xray.cloud.getxray.app
  XRAY_FAILURE_DETAILS   (optional)  default 1. For every non-PASS case, read its
                         results/<date>/QA-xxxx-report.md and send to the test run:
                         - comment: verdict + one line per FAIL/BLOCKED assertion,
                           "<ID> | <status> | <actual>" (600 chars/line, 2000 total),
                           the same idea as web/playwright/lib/xray.js (qa PR #8712)
                         - evidence: the report .md and the newest screenshot in
                           .playwright-out/QA-xxxx/ (each file <= 5 MB)
                         Set to 0 to send status only (the old behaviour).
  XRAY_ADD_DEFECTS       (optional)  default 0. Set to 1 to also add the open linked
                         bugs that the report marks REPRODUCED as defects on the run.
Args:
  1: path to summary.json
  2: (optional) summary text for the execution
  3: (optional) Xray Test Plan key to link the execution under (e.g. QA-4325)
"""
import base64, glob, json, os, re, sys, urllib.request, urllib.error
from datetime import datetime, timezone

def log(*a): print(*a, file=sys.stderr)

# magpie verdict -> Xray Cloud status. Adjust here if your Xray uses custom statuses.
STATUS_MAP = {"PASS": "PASSED", "FAIL": "FAILED", "BLOCKED": "FAILED",
              "TIMEOUT": "FAILED", "SKIPPED": "TODO", "UNKNOWN": "TODO"}

LINE_MAX, COMMENT_MAX, EVIDENCE_MAX_BYTES = 600, 2000, 5 * 1024 * 1024
BAD_STATUS = re.compile(r"^\**\s*(FAIL|BLOCKED|TIMEOUT|NOT RUN)\b", re.I)
BUG_KEY = re.compile(r"\b(?:LFMP|APPS|DATA|LFAI)-\d+\b")

def _clip(text, n):
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= n else text[: n - 1] + "…"

def _cells(row):
    return [c.strip() for c in row.strip().strip("|").split("|")]

def _section(md, title):
    """Body of the first '## <title>...' section (case-insensitive), or ''."""
    m = re.search(rf"^##\s+{title}[^\n]*\n(.*?)(?=^##\s|\Z)", md, re.I | re.M | re.S)
    return m.group(1) if m else ""

def parse_report(md):
    """-> (verdict line, ['ID | STATUS | actual', ...], [reproduced bug keys])"""
    found = next((l for l in md.splitlines() if re.search(r"\bverdict\b", l, re.I)), "") or \
            next((l for l in md.splitlines() if re.match(r"^#\s+QA-\d+\s+—\s+TIMEOUT", l)), "")
    verdict = _clip(found.replace("*", "").lstrip("# "), LINE_MAX) if found else ""
    lines, header = [], []
    for row in _section(md, "Assertions").splitlines():
        if not row.strip().startswith("|") or re.match(r"^\|[\s:|-]+\|?$", row.strip()):
            continue
        cells = _cells(row)
        if not header and any(c.lower() == "status" for c in cells):
            header = [c.lower() for c in cells]
            continue
        hit = next((i for i, c in enumerate(cells) if BAD_STATUS.match(c)), None)
        if hit is None:
            continue
        status = BAD_STATUS.match(cells[hit]).group(1).upper()
        if "actual" in header and header.index("actual") < len(cells):
            actual = cells[header.index("actual")]
        else:
            actual = cells[hit - 1] if hit > 0 else ""
        extra = cells[hit][len(BAD_STATUS.match(cells[hit]).group(0)):].strip(" —-*")
        if extra:
            actual = f"{actual} ({extra})" if actual else extra
        lines.append(_clip(f"{cells[0]} | {status} | {actual}", LINE_MAX))
    bugs = []
    for line in _section(md, "Known bugs").splitlines():
        if "REPRODUCED" in line.upper() and "NOT REPRODUCED" not in line.upper():
            bugs += [k for k in BUG_KEY.findall(line) if k not in bugs]
    return verdict, lines, bugs

def build_comment(verdict, lines):
    parts = [p for p in [verdict] + lines if p]
    out = []
    for i, part in enumerate(parts):
        more = f"… {len(parts) - i} more, see the attached report"
        # keep room for the "more" line in case later parts don't fit
        if len("\n".join(out + [part, more])) > COMMENT_MAX and len("\n".join(parts[: len(out)] + parts[i:])) > COMMENT_MAX:
            out.append(more)
            break
        out.append(part)
    return "\n".join(out)[:COMMENT_MAX]

def _evidence(path, content_type):
    try:
        if os.path.getsize(path) > EVIDENCE_MAX_BYTES:
            log(f"   skip evidence {path}: larger than {EVIDENCE_MAX_BYTES} bytes"); return None
        with open(path, "rb") as f:
            return {"data": base64.b64encode(f.read()).decode(), "filename": os.path.basename(path),
                    "contentType": content_type}
    except OSError as e:
        log(f"   skip evidence {path}: {e}"); return None

def failure_details(case, add_defects):
    """Extra Xray fields (comment, evidence, defects) for one non-PASS case."""
    key, report = case.get("id", ""), case.get("report") or ""
    extra, evidence = {}, []
    md = ""
    if report and os.path.isfile(report):
        with open(report, encoding="utf-8", errors="replace") as f:
            md = f.read()
        ev = _evidence(report, "text/markdown")
        if ev: evidence.append(ev)
    else:
        log(f"   {key}: no report file ({report or 'not in summary.json'})")
    shots = sorted(glob.glob(os.path.join(".playwright-out", key, "*.png")), key=os.path.getmtime)
    if shots:
        ev = _evidence(shots[-1], "image/png")
        if ev: evidence.append(ev)
    verdict, lines, bugs = parse_report(md) if md else ("", [], [])
    comment = build_comment(verdict or f"magpie verdict: {case.get('status', 'UNKNOWN')}", lines)
    if comment: extra["comment"] = comment
    if evidence: extra["evidence"] = evidence
    if add_defects and bugs: extra["defects"] = bugs
    return extra

def post(url, data, headers):
    req = urllib.request.Request(url, data=json.dumps(data).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode()

def main():
    if len(sys.argv) < 2:
        log("usage: xray_report.py <summary.json> [summary_text] [test_plan_key]"); sys.exit(2)
    summary_path = sys.argv[1]
    summary_text = sys.argv[2] if len(sys.argv) > 2 else "magpie regression run"
    plan_key     = sys.argv[3] if len(sys.argv) > 3 else os.environ.get("XRAY_TEST_PLAN", "")
    cid, csec    = os.environ.get("XRAY_CLIENT_ID", ""), os.environ.get("XRAY_CLIENT_SECRET", "")
    base         = os.environ.get("XRAY_BASE", "https://xray.cloud.getxray.app").rstrip("/")
    if not (cid and csec):
        log("ERROR: XRAY_CLIENT_ID / XRAY_CLIENT_SECRET not set"); sys.exit(1)

    details     = os.environ.get("XRAY_FAILURE_DETAILS", "1") != "0"
    add_defects = os.environ.get("XRAY_ADD_DEFECTS", "0") == "1"

    s = json.load(open(summary_path))
    tests = []
    for c in s.get("cases", []):
        key = c.get("id", "")
        if not key.startswith("QA-"):
            continue
        status = c.get("status", "UNKNOWN")
        entry = {"testKey": key, "status": STATUS_MAP.get(status, "TODO")}
        if details and status != "PASS":
            try:
                entry.update(failure_details(c, add_defects))
            except Exception as e:   # details are best effort; never block the status upload
                log(f"   {key}: could not build failure details: {type(e).__name__}: {e}")
        tests.append(entry)
    if not tests:
        log("ERROR: no QA-* cases in summary.json — nothing to import"); sys.exit(1)
    log(f">> {len(tests)} results to import (plan={plan_key or 'none'})")

    # 1) authenticate -> bearer token (response body is the quoted token string)
    token = json.loads(post(f"{base}/api/v2/authenticate",
                             {"client_id": cid, "client_secret": csec},
                             {"Content-Type": "application/json"}))

    # 2) import/execution -> creates a new Test Execution, returns its key
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z")
    # `project` tells Xray which Jira project to create the Test Execution issue in. Without it
    # (and without a testPlanKey to infer from) Xray returns "Create issue failed".
    info = {"project": os.environ.get("XRAY_PROJECT", "QA"),
            "summary": summary_text, "description": "Created by the magpie Jenkins pipeline.",
            "startDate": now, "finishDate": now}
    if plan_key:
        info["testPlanKey"] = plan_key
    resp = post(f"{base}/api/v2/import/execution", {"info": info, "tests": tests},
                {"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    key = json.loads(resp).get("key", "")
    if not key:
        log(f"ERROR: no execution key in Xray response: {resp}"); sys.exit(1)
    log(f">> created Xray execution {key}")
    print(key)   # STDOUT: the one line the pipeline captures

if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as e:
        log(f"ERROR: Xray HTTP {e.code}: {e.read().decode(errors='ignore')}"); sys.exit(1)
    except urllib.error.URLError as e:
        log(f"ERROR: Xray unreachable: {e.reason}"); sys.exit(1)
    except Exception as e:
        log(f"ERROR: {type(e).__name__}: {e}"); sys.exit(1)
