#!/usr/bin/env python3
"""
Bluestone SEO Dashboard Generator with Strategy Pivot (July 16, 2026)
====================================================================
Partitions blogs into:
  - New Strategy (Published >= July 16, 2026)
  - Legacy Strategy (Published < July 16, 2026)
"""

import os
import json
import sys
import html
import time
from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FuturesTimeout
from datetime import datetime, timedelta
from pathlib import Path
import requests
import csv

from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

SCOPES = ["https://www.googleapis.com/auth/webmasters.readonly"]
SITE_URL = "sc-domain:bluestone.com"

SCRIPT_DIR = Path(__file__).parent
TOKEN_FILE = SCRIPT_DIR / "gsc_token.json"
DASHBOARD_DIR = SCRIPT_DIR.parent / "dashboard"
DATA_JSON_PATH = DASHBOARD_DIR / "dashboard_data.json"
INDEXED_HISTORY_PATH = SCRIPT_DIR / "indexed_urls_history.json"

WP_URL = "https://blog.bluestone.com/wp-json/wp/v2/posts"
# Load local .env if present
ENV_FILE = SCRIPT_DIR.parent / ".env"
if ENV_FILE.exists():
    with open(ENV_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())

WP_AUTH = (os.environ["WP_USER"], os.environ["WP_APP_PASSWORD"])

STRATEGY_PIVOT_DATE = datetime(2026, 7, 16)

END_DATE = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d")
START_DATE_30D = (datetime.now() - timedelta(days=31)).strftime("%Y-%m-%d")  # 30 days inclusive, ending END_DATE
START_DATE_180D = (datetime.now() - timedelta(days=180)).strftime("%Y-%m-%d")
START_DATE_365D = (datetime.now() - timedelta(days=365)).strftime("%Y-%m-%d")
START_DATE = START_DATE_30D

def normalize_url(url):
    if not url:
        return ""
    url = url.strip()
    if not url.endswith('/'):
        url += '/'
    return url

def extract_slug(url):
    return url.strip().rstrip('/').split('/')[-1]

def gsc_article_url(raw_url):
    """The article a GSC page row belongs to. GSC lists every '#section' jump link and every
    '?utm_...' RSS copy as its own URL; they belong to the article itself."""
    return normalize_url(raw_url.split('#', 1)[0].split('?', 1)[0])

def merge_gsc_row(p_map, keys, item):
    """Add one GSC page row to p_map under keys, merging rows of the same article.
    Clicks add up (a click lands on one URL). Impressions and position come from the
    article's main row: a jump link is shown inside the article's own result, so adding
    its impressions would count the same search result twice."""
    cur = p_map.get(keys[0])
    if cur is None:
        merged = dict(item)
    else:
        merged = dict(cur)
        merged["clicks"] = cur.get("clicks", 0) + item.get("clicks", 0)
        if item.get("impressions", 0) > cur.get("impressions", 0):
            merged["impressions"] = item["impressions"]
            merged["position"] = item["position"]
        if "ctr" in merged:
            merged["ctr"] = round(merged["clicks"] / merged["impressions"] * 100, 2) if merged["impressions"] else 0.0
    for k in keys:
        p_map[k] = merged

def fetch_wp_page(page):
    url = f"{WP_URL}?per_page=100&page={page}&status=publish&_fields=id,date,link,title,slug"
    for attempt in range(1, 4):
        try:
            r = requests.get(url, auth=WP_AUTH, timeout=25)
            if r.status_code == 200:
                data = r.json()
                if isinstance(data, list):
                    return page, data
            elif r.status_code == 400:
                # Beyond last page
                return page, []
            else:
                print(f"⚠️ WP page {page} attempt {attempt} returned status {r.status_code}")
        except Exception as e:
            print(f"⚠️ WP page {page} attempt {attempt} error: {e}")
        time.sleep(1)
    print(f"❌ Failed to fetch WP page {page} after 3 attempts.")
    return page, []

def fetch_wp_posts_parallel(max_pages=None):
    total_pages = 20
    try:
        head_res = requests.get(
            f"{WP_URL}?per_page=100&page=1&status=publish&_fields=id",
            auth=WP_AUTH,
            timeout=15
        )
        if "X-WP-TotalPages" in head_res.headers:
            total_pages = int(head_res.headers["X-WP-TotalPages"])
            print(f"📡 WordPress reports {head_res.headers.get('X-WP-Total')} total posts across {total_pages} pages.")
    except Exception as e:
        print(f"⚠️ Unable to query X-WP-TotalPages, defaulting to {total_pages} pages. ({e})")

    pages_to_fetch = max_pages if max_pages else total_pages
    print(f"📥 Fetching WordPress posts ({pages_to_fetch} pages)...")
    all_posts_map = {}
    with ThreadPoolExecutor(max_workers=6) as executor:
        futures = [executor.submit(fetch_wp_page, p) for p in range(1, pages_to_fetch + 1)]
        for f in as_completed(futures):
            page_num, posts = f.result()
            if posts:
                all_posts_map[page_num] = posts
    
    all_posts = []
    for p in sorted(all_posts_map.keys()):
        all_posts.extend(all_posts_map[p])
    
    print(f"✅ Total fetched WP posts: {len(all_posts)}")
    return all_posts

GOLD_RATE_PREFIX = "https://blog.bluestone.com/gold-rate/"
WP_PAGES_URL = "https://blog.bluestone.com/wp-json/wp/v2/pages"

def fetch_gold_rate_pages():
    """Published WordPress pages under /gold-rate/ (India hub, state and city gold rate pages).
    They count toward the weekly publishing target (email and dashboard add them by publish date),
    but stay out of the blog lists and blog search stats; the dashboard shows them on their own."""
    pages, page = [], 1
    while True:
        try:
            r = requests.get(f"{WP_PAGES_URL}?per_page=100&page={page}&status=publish"
                             "&_fields=id,date,modified,link,title", auth=WP_AUTH, timeout=25)
        except Exception as e:
            print(f"⚠️ Gold rate pages: WP pages request failed ({e})")
            break
        if r.status_code != 200:
            break
        batch = r.json()
        if not isinstance(batch, list) or not batch:
            break
        pages += [p for p in batch if normalize_url(p.get("link", "")).startswith(GOLD_RATE_PREFIX)]
        if page >= int(r.headers.get("X-WP-TotalPages", page)):
            break
        page += 1
    print(f"🪙 Gold rate pages on WordPress: {len(pages)}")
    return pages

def gold_fresh_search_data(service):
    """Clicks/impressions and queries for /gold-rate/ pages over the last 30 days up to today,
    using Google's fresh data: these pages are new, and the blog window stops 2 days back."""
    today = datetime.now().strftime("%Y-%m-%d")
    body = {"startDate": START_DATE_30D, "endDate": today, "dataState": "all", "rowLimit": 25000,
            "dimensionFilterGroups": [{"filters": [{"dimension": "page", "operator": "includingRegex",
                                                    "expression": r"^https://blog\.bluestone\.com/gold-rate/"}]}]}
    pages, queries = {}, {}
    try:
        for r in service.searchanalytics().query(siteUrl=SITE_URL, body=dict(body, dimensions=["page"])).execute().get("rows", []):
            item = {"clicks": int(r.get("clicks", 0)), "impressions": int(r.get("impressions", 0)),
                    "ctr": round(r.get("ctr", 0) * 100, 2), "position": round(r.get("position", 0), 1)}
            merge_gsc_row(pages, (gsc_article_url(r["keys"][0]),), item)
        for r in service.searchanalytics().query(siteUrl=SITE_URL, body=dict(body, dimensions=["page", "query"])).execute().get("rows", []):
            q = {"query": r["keys"][1], "clicks": int(r.get("clicks", 0)), "impressions": int(r.get("impressions", 0)),
                 "ctr": round(r.get("ctr", 0) * 100, 2), "position": round(r.get("position", 0), 1)}
            merge_gsc_row(queries.setdefault(gsc_article_url(r["keys"][0]), {}), (q["query"],), q)
    except Exception as e:
        print(f"⚠️ Gold rate pages: fresh GSC query failed ({e})")
    queries = {k: sorted(v.values(), key=lambda x: (x["clicks"], x["impressions"]), reverse=True) for k, v in queries.items()}
    return pages, queries

INSPECT_WORKERS = 10
INSPECT_CALL_TIMEOUT = 20  # seconds for one URL
INSPECT_BUDGET = 60        # seconds for all URLs; the Apps Script mailer gives up after 5 minutes in total

def gold_index_status(creds, links):
    """Google's URL Inspection verdict for each gold rate page (one call per page; quota is 2,000/day).
    Runs in parallel within INSPECT_BUDGET; a page with no answer in time is left out, and
    'In Google' then falls back to the indexed history."""
    def inspect(link):
        with AuthorizedSession(creds) as session:  # one session per call: sessions are not thread-safe
            r = session.post("https://searchconsole.googleapis.com/v1/urlInspection/index:inspect",
                             json={"inspectionUrl": link, "siteUrl": SITE_URL},
                             timeout=INSPECT_CALL_TIMEOUT, max_allowed_time=INSPECT_CALL_TIMEOUT)
        r.raise_for_status()
        st = r.json().get("inspectionResult", {}).get("indexStatusResult", {})
        return {"indexed": st.get("verdict") == "PASS", "coverage": st.get("coverageState", ""),
                "last_crawl": (st.get("lastCrawlTime") or "")[:10]}

    out, started = {}, time.time()
    executor = ThreadPoolExecutor(max_workers=INSPECT_WORKERS)
    futures = {executor.submit(inspect, link): link for link in links}
    try:
        for f in as_completed(futures, timeout=INSPECT_BUDGET):
            try:
                out[futures[f]] = f.result()
            except Exception as e:
                print(f"⚠️ URL Inspection failed for {futures[f]}: {e}")
    except FuturesTimeout:
        print(f"⚠️ URL Inspection stopped after {INSPECT_BUDGET}s")
    finally:
        for f in futures:
            f.cancel()
        executor.shutdown(wait=False)
    print(f"🔎 URL Inspection: {sum(v['indexed'] for v in out.values())} indexed, "
          f"{len(out)}/{len(links)} gold rate pages checked in {time.time() - started:.0f}s")
    return out

def build_gold_rate_pages(wp_pages, gsc_page_map, queries_by_page, first_indexed_map, w3_page_map, indexed_history, service=None, creds=None):
    """Rows for the Gold rate pages section. GSC is matched on the full URL only, because
    city slugs such as 'delhi' could clash with a blog post's slug. With a service, search numbers
    come from fresh data up to today and 'In Google' from URL Inspection."""
    if service is not None:
        fresh_pages, fresh_queries = gold_fresh_search_data(service)
        gsc_page_map, queries_by_page = fresh_pages, fresh_queries
        status = gold_index_status(creds, [normalize_url(p.get("link", "")) for p in wp_pages])
    else:
        status = {}
    rows = []
    links = [normalize_url(p.get("link", "")) for p in wp_pages]
    for p in wp_pages:
        link = normalize_url(p.get("link", ""))
        depth = len(link[len(GOLD_RATE_PREFIX):].strip("/").split("/")) if link != GOLD_RATE_PREFIX else 0
        if depth == 1 and not any(o != link and o.startswith(link) for o in links):
            depth = 2  # a top-level city with no state page above it, e.g. /gold-rate/delhi/
        gsc = gsc_page_map.get(link) or {"clicks": 0, "impressions": 0, "ctr": 0.0, "position": 0.0}
        queries = queries_by_page.get(link) or []
        if gsc["impressions"] > 0:
            indexed_history.add(link)
        rows.append({
            "wp_id": p.get("id"),
            "title": html.unescape(p.get("title", {}).get("rendered", "")),
            "link": link,
            "type": ["India", "State", "City"][min(depth, 2)],
            "published_date": (p.get("date") or "")[:10],
            "raw_date": p.get("date") or "",
            "last_updated": (p.get("modified") or "")[:16].replace("T", " "),
            "clicks": gsc["clicks"],
            "impressions": gsc["impressions"],
            "ctr": gsc["ctr"],
            "position": gsc["position"],
            "last_week_impressions": (w3_page_map.get(link) or {}).get("impressions", 0),
            "first_seen": first_indexed_map.get(link, ""),
            "in_google": status[link]["indexed"] if link in status else link in indexed_history,
            "coverage": (status.get(link) or {}).get("coverage", ""),
            "last_crawl": (status.get(link) or {}).get("last_crawl", ""),
            "top_queries": [{"query": q["query"], "clicks": q["clicks"], "impressions": q["impressions"],
                             "position": q["position"]} for q in queries[:5]],
        })
    rows.sort(key=lambda r: (["India", "State", "City"].index(r["type"]), -r["impressions"], r["title"]))
    clicks = sum(r["clicks"] for r in rows)
    imps = sum(r["impressions"] for r in rows)
    positions = [r["position"] for r in rows if r["position"] > 0]
    return {
        "summary": {
            "count": len(rows),
            "in_google": sum(r["in_google"] for r in rows),
            "total_clicks": clicks,
            "total_impressions": imps,
            "ctr": round(clicks / imps * 100, 2) if imps else 0.0,
            "avg_position": round(sum(positions) / len(positions), 1) if positions else 0.0,
        },
        "pages": rows,
    }

def fetch_gsc_data(service):
    print("📊 Querying Google Search Console API...")
    
    # 1. Page metrics (paginated)
    p_rows = []
    start_row = 0
    row_limit = 25000
    while True:
        p_req = {
            "startDate": START_DATE,
            "endDate": END_DATE,
            "dimensions": ["page"],
            "dimensionFilterGroups": [{
                "filters": [{
                    "dimension": "page",
                    "operator": "includingRegex",
                    "expression": r"^https://blog\.bluestone\.com/"
                }]
            }],
            "rowLimit": row_limit,
            "startRow": start_row,
            "dataState": "all"
        }
        p_res = service.searchanalytics().query(siteUrl=SITE_URL, body=p_req).execute()
        batch = p_res.get("rows", [])
        p_rows.extend(batch)
        if len(batch) < row_limit:
            break
        start_row += len(batch)

    print(f"   Fetched {len(p_rows)} blog pages from GSC.")

    gsc_page_map = {}
    for r in p_rows:
        norm_url = gsc_article_url(r["keys"][0])
        slug = extract_slug(norm_url)
        item = {
            "page": norm_url,
            "clicks": int(r.get("clicks", 0)),
            "impressions": int(r.get("impressions", 0)),
            "ctr": round(r.get("ctr", 0) * 100, 2),
            "position": round(r.get("position", 0), 1)
        }
        merge_gsc_row(gsc_page_map, (norm_url, norm_url.rstrip('/'), slug), item)

    # 2. Page + Query metrics (paginated to fetch all 16,800+ rows)
    pq_rows = []
    start_row = 0
    while True:
        pq_req = {
            "startDate": START_DATE,
            "endDate": END_DATE,
            "dimensions": ["page", "query"],
            "dimensionFilterGroups": [{
                "filters": [{
                    "dimension": "page",
                    "operator": "includingRegex",
                    "expression": r"^https://blog\.bluestone\.com/"
                }]
            }],
            "rowLimit": row_limit,
            "startRow": start_row,
            "dataState": "all"
        }
        pq_res = service.searchanalytics().query(siteUrl=SITE_URL, body=pq_req).execute()
        batch = pq_res.get("rows", [])
        pq_rows.extend(batch)
        if len(batch) < row_limit:
            break
        start_row += len(batch)

    print(f"   Fetched {len(pq_rows)} page+query pairs from GSC.")

    queries_by_page = {}
    for r in pq_rows:
        norm_url = gsc_article_url(r["keys"][0])
        slug = extract_slug(norm_url)
        q_item = {
            "query": r["keys"][1],
            "clicks": int(r.get("clicks", 0)),
            "impressions": int(r.get("impressions", 0)),
            "ctr": round(r.get("ctr", 0) * 100, 2),
            "position": round(r.get("position", 0), 1)
        }
        q_map = queries_by_page.setdefault(norm_url, {})
        merge_gsc_row(q_map, (q_item["query"],), q_item)
        queries_by_page[norm_url.rstrip('/')] = q_map
        queries_by_page[slug] = q_map

    for k in list(queries_by_page):
        if isinstance(queries_by_page[k], dict):
            queries_by_page[k] = sorted(queries_by_page[k].values(), key=lambda x: (x['clicks'], x['impressions']), reverse=True)

    # 3. Page + Date metrics (to extract exact First Indexed Date per page)
    pd_rows = []
    start_row = 0
    while True:
        pd_req = {
            "startDate": START_DATE,
            "endDate": END_DATE,
            "dimensions": ["page", "date"],
            "dimensionFilterGroups": [{
                "filters": [{
                    "dimension": "page",
                    "operator": "includingRegex",
                    "expression": r"^https://blog\.bluestone\.com/"
                }]
            }],
            "rowLimit": row_limit,
            "startRow": start_row,
            "dataState": "all"
        }
        pd_res = service.searchanalytics().query(siteUrl=SITE_URL, body=pd_req).execute()
        batch = pd_res.get("rows", [])
        pd_rows.extend(batch)
        if len(batch) < row_limit:
            break
        start_row += len(batch)

    first_indexed_map = {}
    for r in pd_rows:
        raw_url = r["keys"][0]
        date_str = r["keys"][1]
        impressions = int(r.get("impressions", 0))
        if impressions > 0:
            norm_url = gsc_article_url(raw_url)
            slug = extract_slug(norm_url)
            for key in (norm_url, norm_url.rstrip('/'), slug):
                if key not in first_indexed_map or date_str < first_indexed_map[key]:
                    first_indexed_map[key] = date_str

    print(f"   Detected First Indexed Date for {len(first_indexed_map)} blog pages.")

    # 4. Daily trends (Date dimension for 365 days / 12 Months)
    dt_req = {
        "startDate": START_DATE_365D,
        "endDate": END_DATE,
        "dimensions": ["date"],
        "dimensionFilterGroups": [{
            "filters": [{
                "dimension": "page",
                "operator": "includingRegex",
                "expression": r"^https://blog\.bluestone\.com/"
            }]
        }],
        "rowLimit": 2500,
        "dataState": "all"
    }
    dt_res = service.searchanalytics().query(siteUrl=SITE_URL, body=dt_req).execute()
    raw_daily_rows = dt_res.get("rows", [])
    # Impressions without '#' jump-link URLs, which repeat the article's own impression;
    # clicks stay from the full query. Same rule as the per-article numbers.
    dt_req_nofrag = json.loads(json.dumps(dt_req))
    dt_req_nofrag["dimensionFilterGroups"][0]["filters"].append(
        {"dimension": "page", "operator": "excludingRegex", "expression": "#"})
    nofrag_imp = {r["keys"][0]: r.get("impressions", 0) for r in
                  service.searchanalytics().query(siteUrl=SITE_URL, body=dt_req_nofrag).execute().get("rows", [])}
    for r in raw_daily_rows:
        r["impressions"] = nofrag_imp.get(r["keys"][0], 0)
    # 5. Devices
    dev_req = {
        "startDate": START_DATE,
        "endDate": END_DATE,
        "dimensions": ["device"],
        "dimensionFilterGroups": [{
            "filters": [{
                "dimension": "page",
                "operator": "includingRegex",
                "expression": r"^https://blog\.bluestone\.com/"
            }]
        }],
        "rowLimit": 10,
        "dataState": "all"
    }
    dev_res = service.searchanalytics().query(siteUrl=SITE_URL, body=dev_req).execute()
    devices = []
    for r in dev_res.get("rows", []):
        devices.append({
            "device": r["keys"][0].upper(),
            "clicks": int(r.get("clicks", 0)),
            "impressions": int(r.get("impressions", 0)),
            "ctr": round(r.get("ctr", 0) * 100, 2),
            "position": round(r.get("position", 0), 1)
        })

    # 6. Fixed Calendar Weeks (Monday to Sunday) for 3-week rank breakdown progress
    now_dt = datetime.strptime(END_DATE, "%Y-%m-%d") + timedelta(days=1)  # rank weeks end on the last Sunday the GSC window covers
    curr_mon = datetime(now_dt.year, now_dt.month, now_dt.day) - timedelta(days=now_dt.weekday())

    w3_end = curr_mon - timedelta(days=1)       # Sunday of previous completed week
    w3_start = curr_mon - timedelta(days=7)     # Monday of previous completed week

    w2_end = w3_start - timedelta(days=1)
    w2_start = w3_start - timedelta(days=7)

    w1_end = w2_start - timedelta(days=1)
    w1_start = w2_start - timedelta(days=7)

    week_labels = [
        f"{w1_start.strftime('%d %b')} - {w1_end.strftime('%d %b')}",
        f"{w2_start.strftime('%d %b')} - {w2_end.strftime('%d %b')}",
        f"{w3_start.strftime('%d %b')} - {w3_end.strftime('%d %b')}"
    ]

    def fetch_weekly_page_map(s_date, e_date):
        req = {
            "startDate": s_date.strftime("%Y-%m-%d"),
            "endDate": e_date.strftime("%Y-%m-%d"),
            "dimensions": ["page"],
            "dimensionFilterGroups": [{
                "filters": [{
                    "dimension": "page",
                    "operator": "includingRegex",
                    "expression": r"^https://blog\.bluestone\.com/"
                }]
            }],
            "rowLimit": 10000
            # Final data only: fresh ("all") data for the newest week lists roughly 1.7x as many
            # pages as it does once Google finalises it, so the latest week looked like a big rank jump.
        }
        res = service.searchanalytics().query(siteUrl=SITE_URL, body=req).execute()
        p_map = {}
        for r in res.get("rows", []):
            norm_url = gsc_article_url(r["keys"][0])
            slug = extract_slug(norm_url)
            item = {
                "clicks": int(r.get("clicks", 0)),
                "impressions": int(r.get("impressions", 0)),
                "position": round(r.get("position", 0), 1)
            }
            merge_gsc_row(p_map, (norm_url, norm_url.rstrip('/'), slug), item)
        return p_map

    print("📊 Querying GSC 3-week rank progress data...")
    w1_page_map = fetch_weekly_page_map(w1_start, w1_end)
    w2_page_map = fetch_weekly_page_map(w2_start, w2_end)
    w3_page_map = fetch_weekly_page_map(w3_start, w3_end)

    return gsc_page_map, queries_by_page, raw_daily_rows, devices, first_indexed_map, w1_page_map, w2_page_map, w3_page_map, week_labels

def get_health_tier(pos, impressions):
    if pos > 0 and pos <= 3:
        return "Top 3 Rank", "success", "🟢"
    elif pos > 3 and pos <= 10:
        return "Page 1 (Pos 4-10)", "info", "🔵"
    elif pos > 10 and pos <= 20:
        return "Striking Distance (11-20)", "warning", "🟡"
    elif pos > 20:
        return "Low Rank (>20)", "danger", "🔴"
    elif impressions > 0:
        return "Indexed (No Rank)", "neutral", "⚪"
    else:
        return "New / Pending Index", "secondary", "⏳"

def load_indexed_history():
    """Load persistent set of URLs ever seen as indexed."""
    if INDEXED_HISTORY_PATH.exists():
        try:
            with open(INDEXED_HISTORY_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                return set(data.get("indexed_urls", []))
        except Exception:
            pass
    return set()

def save_indexed_history(indexed_set):
    """Save persistent set of indexed URLs."""
    with open(INDEXED_HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump({"indexed_urls": sorted(indexed_set), "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M")}, f, indent=2)

def compute_group_stats(group_list, persistent_indexed_urls=None):
    clicks = sum(b["clicks"] for b in group_list)
    impressions = sum(b["impressions"] for b in group_list)
    ctrs = [b["ctr"] for b in group_list if b["impressions"] > 0]
    positions = [b["position"] for b in group_list if b["position"] > 0]
    
    # Use persistent indexed count if available (never goes down)
    if persistent_indexed_urls is not None:
        indexed_count = len([b for b in group_list if normalize_url(b.get("link", "")) in persistent_indexed_urls or b.get("slug", "") in persistent_indexed_urls])
    else:
        indexed_count = len([b for b in group_list if b["impressions"] > 0])
    
    return {
        "count": len(group_list),
        "total_clicks": clicks,
        "total_impressions": impressions,
        "avg_ctr": round(sum(ctrs)/len(ctrs), 2) if ctrs else 0.0,
        "avg_position": round(sum(positions)/len(positions), 1) if positions else 0.0,
        "indexed_count": indexed_count,
        "indexing_rate": round(indexed_count / len(group_list) * 100, 1) if group_list else 0.0
    }

def main():
    if not TOKEN_FILE.exists():
        print(f"❌ Token file missing: {TOKEN_FILE}")
        sys.exit(1)

    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
    service = build("searchconsole", "v1", credentials=creds)

    # Read previous dataset for BEFORE vs AFTER comparison
    prev_data = {}
    if DATA_JSON_PATH.exists():
        try:
            with open(DATA_JSON_PATH, "r", encoding="utf-8") as f:
                prev_data = json.load(f)
        except Exception:
            pass

    # Load persistent indexed URL history
    indexed_history = load_indexed_history()

    wp_posts = fetch_wp_posts_parallel()
    gsc_page_map, queries_by_page, raw_daily_rows, devices, first_indexed_map, w1_page_map, w2_page_map, w3_page_map, week_labels = fetch_gsc_data(service)
    gold_rate_pages = build_gold_rate_pages(fetch_gold_rate_pages(), gsc_page_map, queries_by_page,
                                            first_indexed_map, w3_page_map, indexed_history, service, creds)

    processed_blogs = []
    seen_urls = set()

    for index, post in enumerate(wp_posts):
        title = html.unescape(post.get("title", {}).get("rendered", "Untitled"))
        link = normalize_url(post.get("link", ""))
        slug = post.get("slug", "") or extract_slug(link)
        date_raw = post.get("date", "")
        
        is_new_strategy = False
        if date_raw:
            try:
                dt = datetime.strptime(date_raw.split("T")[0], "%Y-%m-%d")
                formatted_date = dt.strftime("%b %d, %Y")
                if dt >= STRATEGY_PIVOT_DATE:
                    is_new_strategy = True
            except Exception:
                formatted_date = date_raw
        else:
            formatted_date = "N/A"

        gsc = gsc_page_map.get(link) or gsc_page_map.get(link.rstrip('/')) or gsc_page_map.get(slug) or {
            "clicks": 0,
            "impressions": 0,
            "ctr": 0.0,
            "position": 0.0
        }

        w1_gsc = w1_page_map.get(link) or w1_page_map.get(link.rstrip('/')) or w1_page_map.get(slug) or {"position": 0.0, "impressions": 0}
        w2_gsc = w2_page_map.get(link) or w2_page_map.get(link.rstrip('/')) or w2_page_map.get(slug) or {"position": 0.0, "impressions": 0}
        w3_gsc = w3_page_map.get(link) or w3_page_map.get(link.rstrip('/')) or w3_page_map.get(slug) or {"position": 0.0, "impressions": 0}

        # Detect First Indexed Date
        idx_raw = first_indexed_map.get(link) or first_indexed_map.get(link.rstrip('/')) or first_indexed_map.get(slug)
        first_indexed_date = "Not Indexed Yet"
        indexing_lag_days = None
        if idx_raw:
            try:
                idx_dt = datetime.strptime(idx_raw, "%Y-%m-%d")
                first_indexed_date = idx_dt.strftime("%b %d, %Y")
                if date_raw:
                    pub_dt = datetime.strptime(date_raw.split("T")[0], "%Y-%m-%d")
                    indexing_lag_days = max(0, (idx_dt - pub_dt).days)
            except Exception:
                first_indexed_date = idx_raw
        elif gsc["impressions"] > 0:
            first_indexed_date = "Indexed (Date Pending)"

        q_list = queries_by_page.get(link) or queries_by_page.get(link.rstrip('/')) or queries_by_page.get(slug) or []
        unique_q = []
        seen_q = set()
        for q in q_list:
            if q["query"] not in seen_q:
                seen_q.add(q["query"])
                unique_q.append(q)

        health, health_color, health_icon = get_health_tier(gsc["position"], gsc["impressions"])

        blog_obj = {
            "wp_id": post.get("id"),
            "title": title,
            "link": link,
            "slug": slug,
            "published_date": formatted_date,
            "raw_date": date_raw,
            "first_indexed_date": first_indexed_date,
            "indexing_lag_days": indexing_lag_days,
            "is_new_strategy": is_new_strategy,
            "strategy_label": "🚀 New Strategy (Post-July 16)" if is_new_strategy else "📜 Pre-July 16",
            "strategy_badge": "new-strategy" if is_new_strategy else "legacy-strategy",
            "clicks": gsc["clicks"],
            "impressions": gsc["impressions"],
            "ctr": gsc["ctr"],
            "position": gsc["position"],
            "weekly_rank": {
                "w1_pos": w1_gsc["position"],
                "w1_imp": w1_gsc["impressions"],
                "w2_pos": w2_gsc["position"],
                "w2_imp": w2_gsc["impressions"],
                "w3_pos": w3_gsc["position"],
                "w3_imp": w3_gsc["impressions"],
            },
            "health": health,
            "health_color": health_color,
            "health_icon": health_icon,
            "wp_index": index + 1,
            "top_queries": unique_q[:10]
        }
        processed_blogs.append(blog_obj)
        seen_urls.add(link)
        seen_urls.add(link.rstrip('/'))
        seen_urls.add(slug)

    # Only published WordPress posts count as blogs. GSC URLs that match no published post
    # (the blog home, static pages, unpublished or renamed posts) are left out of the counts;
    # jump links and ?utm copies were already merged into their article above.
    unmatched = sorted({v["page"] for k, v in gsc_page_map.items()
                        if k.startswith("https://") and v["page"] not in seen_urls and v["page"].rstrip('/') not in seen_urls
                        and extract_slug(v["page"]) not in seen_urls})
    print(f"   {len(unmatched)} GSC URLs match no published post and are not counted, e.g. {unmatched[:5]}")

    # Filter Strategy Groups
    post_july16_blogs = sorted([b for b in processed_blogs if b["is_new_strategy"]], key=lambda x: x["raw_date"], reverse=True)
    pre_july16_blogs = sorted([b for b in processed_blogs if not b["is_new_strategy"]], key=lambda x: (x["clicks"], x["impressions"]), reverse=True)
    top_100_performing = sorted(processed_blogs, key=lambda x: (x["clicks"], x["impressions"]), reverse=True)[:100]
    striking_distance = [b for b in processed_blogs if 10.0 < b["position"] <= 20.0 and b["impressions"] > 500]
    striking_distance = sorted(striking_distance, key=lambda x: x["impressions"], reverse=True)[:100]

    # Update persistent indexed history — add any URL that has impressions > 0 or has a detected first_indexed_date
    for b in processed_blogs:
        idx_str = b.get("first_indexed_date")
        if b.get("impressions", 0) > 0 or (idx_str and idx_str not in ["Not Indexed Yet", "Indexed (Date Pending)"]):
            indexed_history.add(normalize_url(b.get("link", "")))
            if b.get("slug"):
                indexed_history.add(b["slug"])
    save_indexed_history(indexed_history)

    # Flag explicit is_indexed boolean on every blog object
    for b in processed_blogs:
        norm = normalize_url(b.get("link", ""))
        slug = b.get("slug", "")
        b["is_indexed"] = (norm in indexed_history or slug in indexed_history or b.get("impressions", 0) > 0)

    # Build Overall Weekly Trends (Last 10 Weeks) & Monthly Trends (Last 6 Months)
    end_dt = datetime.strptime(END_DATE, "%Y-%m-%d")
    day_of_week = end_dt.weekday()
    current_mon = datetime(end_dt.year, end_dt.month, end_dt.day) - timedelta(days=day_of_week)

    weeks_10 = []
    for i in range(9, -1, -1):
        w_start = current_mon - timedelta(days=i*7)
        w_end = w_start + timedelta(days=6)
        weeks_10.append({
            "w_start": w_start,
            "w_end": w_end,
            "week_label": f"{w_start.strftime('%d %b')} - {w_end.strftime('%d %b')}",
            "clicks": 0,
            "impressions": 0
        })

    months_dict = {}

    for r in raw_daily_rows:
        d_str = r["keys"][0]
        dt = datetime.strptime(d_str, "%Y-%m-%d")
        c = int(r.get("clicks", 0))
        imp = int(r.get("impressions", 0))

        # 10 Weeks
        for w in weeks_10:
            if w["w_start"] <= dt <= w["w_end"]:
                w["clicks"] += c
                w["impressions"] += imp
                break

        # 6 Months
        m_key = dt.strftime("%Y-%m")
        if m_key not in months_dict:
            months_dict[m_key] = {
                "month_label": dt.strftime("%b %Y"),
                "year_month": m_key,
                "clicks": 0,
                "impressions": 0
            }
        months_dict[m_key]["clicks"] += c
        months_dict[m_key]["impressions"] += imp

    weekly_trends_10w = [
        {"week_label": w["week_label"], "clicks": w["clicks"], "impressions": w["impressions"]}
        for w in weeks_10
    ]

    sorted_months = sorted(months_dict.keys())[-12:]
    monthly_trends_12m = [
        {"month_label": months_dict[k]["month_label"], "clicks": months_dict[k]["clicks"], "impressions": months_dict[k]["impressions"]}
        for k in sorted_months
    ]
    monthly_trends_6m = monthly_trends_12m[-6:]

    # Compute Calendar Week publish volumes (Monday to Today vs Prev Monday to Sunday)
    now = datetime.now()
    # Monday of current week
    current_mon = datetime(now.year, now.month, now.day) - timedelta(days=now.weekday())
    prev_mon = current_mon - timedelta(days=7)
    prev_sun = current_mon - timedelta(days=1)

    published_this_week = 0   # Mon to Today
    published_last_week = 0   # Prev Mon to Prev Sun
    published_30d = 0

    for b in processed_blogs:
        date_raw = b.get("raw_date", "")
        if date_raw and "T" in date_raw:
            try:
                dt = datetime.strptime(date_raw.split("T")[0], "%Y-%m-%d")
                if current_mon <= dt <= now:
                    published_this_week += 1
                elif prev_mon <= dt <= prev_sun:
                    published_last_week += 1
                if (now - dt).days <= 30:
                    published_30d += 1
            except Exception:
                pass

    strategy_comparison = {
        "pivot_date": "July 16, 2026",
        "published_this_week": published_this_week,
        "published_last_week": published_last_week,
        "published_last_30_days": published_30d,
        "new_strategy": compute_group_stats(post_july16_blogs, indexed_history),
        "legacy_strategy": compute_group_stats(pre_july16_blogs, indexed_history),
        "overall": compute_group_stats(processed_blogs, indexed_history)
    }

    # Build Post-July 16 Indexing Speed Trend (Daily & Cumulative from July 16 to Today)
    indexing_by_date = {}
    for b in post_july16_blogs:
        idx_str = b.get("first_indexed_date")
        if idx_str and idx_str not in ["Not Indexed Yet", "Indexed (Date Pending)"]:
            try:
                dt = datetime.strptime(idx_str, "%b %d, %Y")
                d_key = dt.strftime("%Y-%m-%d")
                indexing_by_date[d_key] = indexing_by_date.get(d_key, 0) + 1
            except Exception:
                pass

    start_dt = datetime(2026, 7, 16)
    end_dt = datetime.now()
    curr_dt = start_dt

    post_july16_indexing_trend = []
    cumulative = 0
    while curr_dt <= end_dt:
        d_key = curr_dt.strftime("%Y-%m-%d")
        daily_count = indexing_by_date.get(d_key, 0)
        cumulative += daily_count
        is_api_phase = (curr_dt >= datetime(2026, 7, 30))
        
        post_july16_indexing_trend.append({
            "date": d_key,
            "date_formatted": curr_dt.strftime("%d %b"),
            "daily_indexed": daily_count,
            "cumulative_indexed": cumulative,
            "is_api_phase": is_api_phase,
            "phase_label": "🚀 Indexing API Active" if is_api_phase else "Standard Search Crawl"
        })
        curr_dt += timedelta(days=1)

    # Build Weekly Indexing Progress for New Strategy Blogs (Since July 16)
    weeks_def = [
        {"week_label": "16 Jul - 19 Jul", "start": "2026-07-16", "end": "2026-07-19"},
        {"week_label": "20 Jul - 26 Jul", "start": "2026-07-20", "end": "2026-07-26"},
        {"week_label": "27 Jul - 02 Aug", "start": "2026-07-27", "end": "2026-08-02"},
        {"week_label": "03 Aug - 09 Aug", "start": "2026-08-03", "end": "2026-08-09"},
        {"week_label": "10 Aug - 16 Aug", "start": "2026-08-10", "end": "2026-08-16"}
    ]

    for w in weeks_def:
        w["published"] = 0
        w["newly_indexed"] = 0

    for b in post_july16_blogs:
        pub_d = b.get("raw_date", "")[:10]
        for w in weeks_def:
            if w["start"] <= pub_d <= w["end"]:
                w["published"] += 1

        if b.get("is_indexed"):
            idx_str = b.get("first_indexed_date", "")
            matched = False
            if idx_str and idx_str not in ["Not Indexed Yet", "Indexed (Date Pending)"]:
                try:
                    dt = datetime.strptime(idx_str, "%b %d, %Y").strftime("%Y-%m-%d")
                    for w in weeks_def:
                        if w["start"] <= dt <= w["end"]:
                            w["newly_indexed"] += 1
                            matched = True
                            break
                except Exception:
                    pass
            if not matched:
                for w in weeks_def:
                    if w["start"] <= pub_d <= w["end"]:
                        w["newly_indexed"] += 1
                        break

    cum_idx = 0
    cum_pub = 0
    weekly_indexing_trend = []
    for w in weeks_def:
        cum_idx += w["newly_indexed"]
        cum_pub += w["published"]
        rate = round((cum_idx / max(1, cum_pub)) * 100, 1)
        weekly_indexing_trend.append({
            "week_label": w["week_label"],
            "published": w["published"],
            "newly_indexed": w["newly_indexed"],
            "cumulative_indexed": cum_idx,
            "cumulative_published": cum_pub,
            "indexing_rate": f"{rate}%"
        })

    now_dt = datetime.strptime(END_DATE, "%Y-%m-%d") + timedelta(days=1)  # rank weeks end on the last Sunday the GSC window covers
    curr_mon = datetime(now_dt.year, now_dt.month, now_dt.day) - timedelta(days=now_dt.weekday())

    w3_end_dt = curr_mon - timedelta(days=1)
    w3_start_dt = curr_mon - timedelta(days=7)

    w2_end_dt = w3_start_dt - timedelta(days=1)
    w2_start_dt = w3_start_dt - timedelta(days=7)

    w1_end_dt = w2_start_dt - timedelta(days=1)
    w1_start_dt = w2_start_dt - timedelta(days=7)

    def compute_3w_breakdown(blog_list):
        def empty_b():
            return {"pos1_3": 0, "pos4_10": 0, "pos11_20": 0, "pos21_plus": 0, "unindexed": 0}
        b1, b2, b3 = empty_b(), empty_b(), empty_b()

        d1_cutoff = w1_end_dt.strftime("%Y-%m-%d")
        d2_cutoff = w2_end_dt.strftime("%Y-%m-%d")
        d3_cutoff = w3_end_dt.strftime("%Y-%m-%d")

        for b in blog_list:
            pub_d = b.get("raw_date", "")[:10]
            w = b.get("weekly_rank", {})

            # W1: Only evaluate if published on or before W1 end date
            if not pub_d or pub_d <= d1_cutoff:
                w1_pos, w1_imp = w.get("w1_pos", 0), w.get("w1_imp", 0)
                if w1_imp == 0: b1["unindexed"] += 1
                elif 0 < w1_pos <= 3: b1["pos1_3"] += 1
                elif 3 < w1_pos <= 10: b1["pos4_10"] += 1
                elif 10 < w1_pos <= 20: b1["pos11_20"] += 1
                else: b1["pos21_plus"] += 1

            # W2: Only evaluate if published on or before W2 end date
            if not pub_d or pub_d <= d2_cutoff:
                w2_pos, w2_imp = w.get("w2_pos", 0), w.get("w2_imp", 0)
                if w2_imp == 0: b2["unindexed"] += 1
                elif 0 < w2_pos <= 3: b2["pos1_3"] += 1
                elif 3 < w2_pos <= 10: b2["pos4_10"] += 1
                elif 10 < w2_pos <= 20: b2["pos11_20"] += 1
                else: b2["pos21_plus"] += 1

            # W3: Only evaluate if published on or before W3 end date
            if not pub_d or pub_d <= d3_cutoff:
                w3_pos, w3_imp = w.get("w3_pos", 0), w.get("w3_imp", 0)
                if w3_imp == 0: b3["unindexed"] += 1
                elif 0 < w3_pos <= 3: b3["pos1_3"] += 1
                elif 3 < w3_pos <= 10: b3["pos4_10"] += 1
                elif 10 < w3_pos <= 20: b3["pos11_20"] += 1
                else: b3["pos21_plus"] += 1

        return {"w1": b1, "w2": b2, "w3": b3}

    rank_breakdown_3w = {
        "week_labels": week_labels,
        "new_strategy": compute_3w_breakdown(post_july16_blogs),
        "legacy_strategy": compute_3w_breakdown(pre_july16_blogs),
        "overall": compute_3w_breakdown(processed_blogs),
        "top100": compute_3w_breakdown(top_100_performing),
        "striking": compute_3w_breakdown(striking_distance)
    }

    payload = {
        "metadata": {
            "generated_at": datetime.now().strftime("%b %d, %Y %I:%M %p"),
            "start_date": START_DATE,
            "end_date": END_DATE,
            "strategy_pivot_date": "2026-07-16",
            "total_wp_posts_fetched": len(wp_posts),
            "total_all_blogs": len(processed_blogs),
            "strategy_comparison": strategy_comparison,
            "rank_breakdown_3w": rank_breakdown_3w
        },
        "post_july16_blogs": post_july16_blogs,
        "pre_july16_blogs": pre_july16_blogs,
        "top_100_performing": top_100_performing,
        "striking_distance": striking_distance,
        "all_blogs": processed_blogs,
        "weekly_trends_10w": weekly_trends_10w,
        "monthly_trends_6m": monthly_trends_6m,
        "monthly_trends_12m": monthly_trends_12m,
        "post_july16_indexing_trend": post_july16_indexing_trend,
        "weekly_indexing_trend": weekly_indexing_trend,
        "devices": devices,
        "gold_rate_pages": gold_rate_pages
    }

    DASHBOARD_DIR.mkdir(parents=True, exist_ok=True)
    with open(DATA_JSON_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)

    # Automatically write fresh unindexed Post-July 16 URLs CSV for Indexing API script
    output_dir = SCRIPT_DIR.parent / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    unindexed_csv_path = output_dir / "unindexed_post_july16_blogs.csv"

    unindexed_new_strat = [
        b for b in post_july16_blogs
        if b.get("first_indexed_date") in ["Not Indexed Yet", "Indexed (Date Pending)"] or b.get("impressions", 0) == 0
    ]

    with open(unindexed_csv_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["wp_id", "title", "link", "published_date"])
        writer.writeheader()
        for b in unindexed_new_strat:
            writer.writerow({
                "wp_id": b.get("wp_id", ""),
                "title": b.get("title", ""),
                "link": b.get("link", ""),
                "published_date": b.get("published_date", "")
            })
    print(f"📄 Generated fresh unindexed CSV ({len(unindexed_new_strat)} URLs) at {unindexed_csv_path.name}")

    # Print BEFORE vs AFTER Comparison Summary
    prev_meta = prev_data.get("metadata", {})
    prev_strat = prev_meta.get("strategy_comparison", {})
    prev_new = prev_strat.get("new_strategy", {})

    prev_total_wp = prev_meta.get("total_wp_posts_fetched", 0)
    prev_post_cnt = prev_new.get("count", 0)
    prev_post_idx = prev_new.get("indexed_count", 0)
    prev_post_clk = prev_new.get("total_clicks", 0)
    prev_post_imp = prev_new.get("total_impressions", 0)

    curr_total_wp = len(wp_posts)
    curr_post_cnt = len(post_july16_blogs)
    curr_post_idx = strategy_comparison["new_strategy"]["indexed_count"]
    curr_post_clk = strategy_comparison["new_strategy"]["total_clicks"]
    curr_post_imp = strategy_comparison["new_strategy"]["total_impressions"]

    def format_diff(curr, prev):
        if not prev:
            return f"{curr:,}"
        diff = curr - prev
        if diff > 0:
            return f"{prev:,} ➔ {curr:,}  (▲ +{diff:,})"
        elif diff < 0:
            return f"{prev:,} ➔ {curr:,}  (▼ {abs(diff):,})"
        else:
            return f"{curr:,}  (No change)"

    print("\n" + "=" * 62)
    print("📊 DASHBOARD UPDATE SUMMARY (BEFORE vs AFTER):")
    print("=" * 62)
    print(f" • Total WP Posts Published : {format_diff(curr_total_wp, prev_total_wp)}")
    print(f" • Post-July 16 Articles    : {format_diff(curr_post_cnt, prev_post_cnt)}")
    print(f" • Post-July 16 Indexed URLs: {format_diff(curr_post_idx, prev_post_idx)}")
    print(f" • Post-July 16 Search Clicks: {format_diff(curr_post_clk, prev_post_clk)}")
    print(f" • Post-July 16 Impressions  : {format_diff(curr_post_imp, prev_post_imp)}")
    print("=" * 62 + "\n")

if __name__ == "__main__":
    main()
