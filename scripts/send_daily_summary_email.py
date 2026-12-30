#!/usr/bin/env python3
"""
BlueStone SEO Dashboard Daily Email Summary with Embedded Visual Graphs
=======================================================================
Reads dashboard_data.json and sends a daily HTML email report with:
  - Key Performance Indicators (Clicks, Impressions, CTR, Avg Rank)
  - Interactive/Static Embedded Chart Images (via QuickChart.io):
      1. Weekly Search Traffic Breakdown (Last 10 Weeks) [Dual-axis line chart]
      2. Cumulative Strategy Indexing Growth (Published vs Indexed) [Area line chart]
  - Visual CSS Progress Meters for Indexing & Portfolio Status
  - Strategy Pivot Indexing Breakdown Table
  - 4-Week Publish Volume Breakdown
  - Top Recently Indexed Articles with Impression Counts

Supported delivery providers:
  1. Resend API (via RESEND_API_KEY)
  2. Standard SMTP (via SMTP_USER, SMTP_PASSWORD, SMTP_HOST, SMTP_PORT)
"""

import os
import re
import sys
import json
import smtplib
import subprocess
import requests
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

SCRIPT_DIR = Path(__file__).parent
DATA_JSON_PATH = SCRIPT_DIR.parent / "dashboard_data.json"
if not DATA_JSON_PATH.exists():
    DATA_JSON_PATH = SCRIPT_DIR.parent / "dashboard" / "dashboard_data.json"

# Load local .env if present
ENV_FILE = SCRIPT_DIR.parent / ".env"
if ENV_FILE.exists():
    with open(ENV_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())

# Festival keeper pages refreshed and expanded count as blogs written in the week of their refresh date
REFRESHED_JSON_PATH = SCRIPT_DIR.parent / "refreshed_blogs.json"
def load_refreshed():
    try:
        with open(REFRESHED_JSON_PATH, "r", encoding="utf-8") as f:
            rows = json.load(f).get("refreshed", [])
        return [r for r in rows if r.get("date")]
    except FileNotFoundError:
        return []

OVERRIDES_JSON_PATH = SCRIPT_DIR.parent / "weekly_publish_overrides.json"
def load_weekly_overrides():
    """{monday_date: (count, note)} from weekly_publish_overrides.json."""
    try:
        with open(OVERRIDES_JSON_PATH, "r", encoding="utf-8") as f:
            rows = json.load(f).get("weeks", [])
    except FileNotFoundError:
        return {}
    out = {}
    for r in rows:
        try:
            out[datetime.strptime(r["start"][:10], "%Y-%m-%d").date()] = (int(r["count"]), r.get("note", ""))
        except Exception:
            continue
    return out

try:
    from ga4_analytics import fetch_ga4_utm_data
except ImportError:
    from scripts.ga4_analytics import fetch_ga4_utm_data

def get_3w_publish_volume(all_blogs, refreshed=(), gold_pages=()):
    now = datetime.now()
    dist_to_mon = now.weekday()
    current_mon = datetime(now.year, now.month, now.day) - timedelta(days=dist_to_mon)
    
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    weeks = []
    for i in range(3):
        w_start = current_mon - timedelta(days=(2 - i) * 7)
        w_end = w_start + timedelta(days=6)
        label = f"{w_start.day} {months[w_start.month - 1]} - {w_end.day} {months[w_end.month - 1]}"
        weeks.append({
            "start": w_start.date(),
            "end": w_end.date(),
            "label": label,
            "is_current": (i == 2),
            "count": 0,
            "refreshed": 0,
            "gold": 0
        })
    
    for b in all_blogs:
        raw = b.get("raw_date", "")
        if raw:
            try:
                dt = datetime.strptime(raw.split("T")[0], "%Y-%m-%d").date()
                for w in weeks:
                    if w["start"] <= dt <= w["end"]:
                        w["count"] += 1
            except Exception:
                pass

    # Gold rate pages (WordPress pages under /gold-rate/) count as blogs in the week they went live,
    # except those already inside a team-given total (gold_rate_pages_in_team_totals_through)
    try:
        _gold_through = json.loads(OVERRIDES_JSON_PATH.read_text(encoding="utf-8")).get("gold_rate_pages_in_team_totals_through", "")
    except Exception:
        _gold_through = ""
    for g in gold_pages:
        day = (g.get("raw_date") or g.get("published_date", ""))[:10]
        if _gold_through and day <= _gold_through:
            continue
        try:
            dt = datetime.strptime(day, "%Y-%m-%d").date()
        except Exception:
            continue
        for w in weeks:
            if w["start"] <= dt <= w["end"]:
                w["count"] += 1
                w["gold"] += 1

    for r in refreshed:
        try:
            dt = datetime.strptime(r["date"][:10], "%Y-%m-%d").date()
        except Exception:
            continue
        for w in weeks:
            if w["start"] <= dt <= w["end"]:
                w["count"] += 1
                w["refreshed"] += 1
    
    # Team-given weekly totals live in weekly_publish_overrides.json, which the dashboard (app.js) reads too
    overrides = load_weekly_overrides()
    for w in weeks:
        if w["start"] in overrides:
            w["count"], w["note"] = overrides[w["start"]]
            w["refreshed"] = 0
            w["gold"] = 0
        else:
            parts = []
            if w["refreshed"]:
                parts.append(f"{w['refreshed']} refreshed pages")
            if w["gold"]:
                parts.append(f"{w['gold']} gold rate pages")
            if parts:
                w["note"] = "incl. " + " + ".join(parts)

    return list(reversed(weeks))

def create_quickchart_url(chart_config, width=620, height=260):
    """Generates a high-res QuickChart image URL for email embedding."""
    try:
        res = requests.post(
            "https://quickchart.io/chart/create",
            json={
                "chart": chart_config,
                "width": width,
                "height": height,
                "backgroundColor": "#ffffff"
            },
            timeout=10
        )
        if res.status_code == 200 and res.json().get("success"):
            return res.json().get("url")
    except Exception as e:
        print(f"⚠️ QuickChart API error: {e}")
    # Fallback to direct GET URL
    return f"https://quickchart.io/chart?c={requests.utils.quote(json.dumps(chart_config))}&w={width}&h={height}&bkg=white"

def generate_report():
    if not DATA_JSON_PATH.exists():
        print(f"❌ Cannot find dashboard_data.json at {DATA_JSON_PATH}")
        sys.exit(1)
        
    with open(DATA_JSON_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
        
    meta = data.get("metadata", {})
    generated_at = meta.get("generated_at", datetime.now().strftime("%b %d, %Y %I:%M %p"))
    report_date = datetime.now().strftime("%-d %b %Y")
    sc = meta.get("strategy_comparison", {})
    new_strat = sc.get("new_strategy", {})
    leg_strat = sc.get("legacy_strategy", {})
    overall = sc.get("overall", {})
    
    all_blogs = data.get("all_blogs", [])
    post_blogs = data.get("post_july16_blogs", [])
    
    # 1. Generate Clean 6-Month Clicks Chart
    m6 = data.get("monthly_trends_6m", [])
    m6_labels = [m.get("month_label", "") for m in m6]
    m6_clicks = [m.get("clicks", 0) for m in m6]
    m6_impressions = [m.get("impressions", 0) for m in m6]

    clicks_chart_config = {
        "type": "line",
        "data": {
            "labels": m6_labels,
            "datasets": [
                {
                    "label": "Monthly Clicks",
                    "data": m6_clicks,
                    "borderColor": "#4f46e5",
                    "backgroundColor": "rgba(79, 70, 229, 0.08)",
                    "fill": True,
                    "borderWidth": 3,
                    "pointRadius": 5,
                    "pointBackgroundColor": "#4f46e5",
                    "pointBorderColor": "#ffffff",
                    "pointBorderWidth": 2,
                    "tension": 0.3
                }
            ]
        },
        "options": {
            "title": {
                "display": True,
                "text": "Monthly Organic Clicks (Last 6 Months)",
                "fontSize": 13,
                "fontColor": "#0f172a",
                "fontStyle": "bold",
                "padding": 10
            },
            "legend": {"display": False},
            "scales": {
                "xAxes": [{"gridLines": {"display": False}, "ticks": {"fontColor": "#64748b", "fontSize": 11}}],
                "yAxes": [{"gridLines": {"color": "#f1f5f9"}, "ticks": {"fontColor": "#64748b", "fontSize": 10, "beginAtZero": True}}]
            }
        }
    }
    clicks_chart_url = create_quickchart_url(clicks_chart_config, width=620, height=210)

    # 2. Generate Clean 6-Month Impressions Chart
    imp_chart_config = {
        "type": "line",
        "data": {
            "labels": m6_labels,
            "datasets": [
                {
                    "label": "Monthly Impressions",
                    "data": m6_impressions,
                    "borderColor": "#0284c7",
                    "backgroundColor": "rgba(2, 132, 199, 0.08)",
                    "fill": True,
                    "borderWidth": 3,
                    "pointRadius": 5,
                    "pointBackgroundColor": "#0284c7",
                    "pointBorderColor": "#ffffff",
                    "pointBorderWidth": 2,
                    "tension": 0.3
                }
            ]
        },
        "options": {
            "title": {
                "display": True,
                "text": "Monthly Organic Impressions (Last 6 Months)",
                "fontSize": 13,
                "fontColor": "#0f172a",
                "fontStyle": "bold",
                "padding": 10
            },
            "legend": {"display": False},
            "scales": {
                "xAxes": [{"gridLines": {"display": False}, "ticks": {"fontColor": "#64748b", "fontSize": 11}}],
                "yAxes": [{"gridLines": {"color": "#f1f5f9"}, "ticks": {"fontColor": "#64748b", "fontSize": 10, "beginAtZero": True}}]
            }
        }
    }
    imp_chart_url = create_quickchart_url(imp_chart_config, width=620, height=210)

    # Business Value & Commercial Metrics
    rank_3w = meta.get("rank_breakdown_3w", {})
    w3_new = rank_3w.get("new_strategy", {}).get("w3", {})
    w3_all = rank_3w.get("overall", {}).get("w3", {})
    striking_articles = data.get("striking_distance", [])
    
    strat_clicks = new_strat.get("total_clicks", 0)
    strat_ctr = new_strat.get("avg_ctr", 0)
    est_ad_value = strat_clicks * 20  # ~₹20 estimated CPC for high-intent jewellery keywords
    
    page1_strat = w3_new.get("pos1_3", 0) + w3_new.get("pos4_10", 0)
    top3_strat = w3_new.get("pos1_3", 0)
    page1_overall = w3_all.get("pos1_3", 0) + w3_all.get("pos4_10", 0)
    striking_count = len(striking_articles)
    
    buying_guides_count = 0
    festive_count = 0
    for b in post_blogs:
        t = b.get("title", "").lower()
        if any(k in t for k in ["price", "rate", "worth", "cost", "buying guide", "how to choose", "vs", "designs", "rings", "necklace", "earrings", "bangles", "kada", "pendant", "gold", "diamond", "platinum"]):
            buying_guides_count += 1
        if any(k in t for k in ["diwali", "dhanteras", "bhai dooj", "navratri", "karwa chauth", "puja", "muhurat", "festival"]):
            festive_count += 1

    # 3-week publish breakdown & target progress
    refreshed_all = load_refreshed()
    weeks_3w = get_3w_publish_volume(all_blogs, refreshed_all, (data.get("gold_rate_pages") or {}).get("pages", []))
    published_this_week = next((w["count"] for w in weeks_3w if w["is_current"]), 0)
    refreshed_this_week = next((w["refreshed"] for w in weeks_3w if w["is_current"]), 0)
    gold_this_week = next((w["gold"] for w in weeks_3w if w["is_current"]), 0)
    _extra = [t for t in (f"{refreshed_this_week} refreshed pages" if refreshed_this_week else "",
                          f"{gold_this_week} gold rate pages" if gold_this_week else "") if t]
    extra_this_week = ("incl. " + " + ".join(_extra)) if _extra else ""
    # Weekly publishing target by the Monday it takes effect; the latest one applies until changed
    WEEKLY_TARGETS = [(datetime(2000, 1, 3).date(), 100), (datetime(2026, 12, 7).date(), 150), (datetime(2026, 12, 28).date(), 120)]
    _cw = next((w for w in weeks_3w if w["is_current"]), None)
    _cw_start = _cw["start"] if _cw else datetime.now().date()
    weekly_target = [t for d, t in WEEKLY_TARGETS if d <= _cw_start][-1]
    target_pct = min(100, int((published_this_week / weekly_target) * 100))
    remaining_blogs = max(0, weekly_target - published_this_week)
    
    # 30-day blog traffic
    overall_clicks = overall.get("total_clicks", 0)
    overall_imp = overall.get("total_impressions", 0)
    # CTR as Google defines it: total clicks / total impressions.
    # (overall["avg_ctr"] is a mean of per-article CTRs, which reads ~40x too high.)
    overall_ctr = round(overall_clicks / overall_imp * 100, 2) if overall_imp else 0
    overall_pos = overall.get("avg_position", 0)

    # GA4 & UTM Campaign Data
    ga4_data = fetch_ga4_utm_data()
    ga4_summary = ga4_data.get("summary", {})
    ga4_campaigns = ga4_data.get("campaigns", [])

    # Reporting periods, shown in the email so every number has its dates
    def _fmt(d, year=True):
        return d.strftime("%-d %b %Y") if year else d.strftime("%-d %b")
    def _period(start_s, end_s):
        try:
            a = datetime.strptime(start_s, "%Y-%m-%d"); b = datetime.strptime(end_s, "%Y-%m-%d")
            return f"{_fmt(a, a.year != b.year)} – {_fmt(b)}"
        except Exception:
            return "last 30 days"
    gsc_period = _period(meta.get("start_date", ""), meta.get("end_date", ""))
    ga4_period = _period(ga4_data.get("start_date", ""), ga4_data.get("end_date", "")) if ga4_data.get("start_date") else "last 30 days"
    cur_week = next((w for w in weeks_3w if w["is_current"]), None)
    week_period = f"Mon {_fmt(cur_week['start'], False)} – Sun {_fmt(cur_week['end'])}" if cur_week else "this week"
    pivot_label = sc.get("pivot_date", "July 16, 2026")

    ga4_campaign_rows = ""
    for c in ga4_campaigns:
        p_title = c.get('title', c.get('campaign', 'Storefront'))
        p_cat = c.get('category', 'Category')
        p_url = c.get('url', 'https://www.bluestone.com')
        p_users = c.get('users', c.get('sessions', 0))
        ga4_campaign_rows += f"""
        <tr style='border-bottom: 1px solid #f1f5f9;'>
          <td style='padding: 8px 10px; font-weight: 600; color: #1e293b; font-size: 12px;'>
            <a href="{p_url}" style="color: #1e293b; text-decoration: none;" target="_blank">{p_title}</a>
          </td>
          <td style='padding: 8px 10px; font-size: 11px;'>
            <span style="background: #eef2ff; color: #4338ca; padding: 2px 7px; border-radius: 4px; font-weight: 600;">{p_cat}</span>
          </td>
          <td style='padding: 8px 10px; text-align: right; font-weight: 700; color: #4f46e5; font-size: 12px;'>{c['sessions']:,}</td>
          <td style='padding: 8px 10px; text-align: right; color: #475569; font-size: 12px;'>{p_users:,}</td>
          <td style='padding: 8px 10px; text-align: right; font-weight: 700; color: #d97706; font-size: 12px;'>{c['conversions']}</td>
        </tr>
        """
    
    # The 6 newest articles, however old: the label must not promise a time window
    blogs_with_date = [b for b in all_blogs if b.get("raw_date")]
    blogs_with_date.sort(key=lambda x: x.get("raw_date", ""), reverse=True)
    recent_published = blogs_with_date[:6]

    recent_published_rows = ""
    # Pages refreshed in the last 7 days go on top of the table with a "Refreshed" badge
    _today = datetime.now().date()
    recent_refreshed = [r for r in refreshed_all
                        if 0 <= (_today - datetime.strptime(r["date"][:10], "%Y-%m-%d").date()).days <= 6]
    recent_refreshed.sort(key=lambda r: r["date"], reverse=True)
    # The table shows 6 rows in all: refreshed and published pages together, newest first
    _merged = [("r", r["date"][:10], r) for r in recent_refreshed] + [("p", b.get("raw_date", "")[:10], b) for b in recent_published]
    _merged.sort(key=lambda x: x[1], reverse=True)
    _merged = _merged[:6]
    recent_refreshed = [x[2] for x in _merged if x[0] == "r"]
    recent_published = [x[2] for x in _merged if x[0] == "p"]
    for r in recent_refreshed:
        r_date = datetime.strptime(r["date"][:10], "%Y-%m-%d").strftime("%b %d, %Y")
        recent_published_rows += f"""
        <tr>
          <td style='padding:9px 12px; border-bottom:1px solid #e2e8f0; font-size:13px;'>
            <a href='{r.get("link", "#")}' style='color:#1e293b; text-decoration:none; font-weight:600;' target='_blank'>{r.get("title", "")}</a>
          </td>
          <td style='padding:9px 12px; border-bottom:1px solid #e2e8f0; font-size:12px; color:#64748b; white-space:nowrap;'>{r_date}</td>
          <td style='padding:9px 12px; border-bottom:1px solid #e2e8f0; font-size:11px; text-align:right;'>
            <span style='background:#fff7ed; color:#c2410c; padding:2px 7px; border-radius:4px; font-weight:600; white-space:nowrap;'>Refreshed</span>
          </td>
        </tr>
        """
    for b in recent_published:
        title = b.get("title", "")
        link = b.get("link", "#")
        pub_date = b.get("published_date", "")
        raw_dt = b.get("raw_date", "")
        if raw_dt:
            try:
                dt_obj = datetime.strptime(raw_dt.split("+")[0].split(".")[0], "%Y-%m-%dT%H:%M:%S")
                pub_date = dt_obj.strftime("%b %d, %Y • %I:%M %p")
            except Exception:
                pass
        recent_published_rows += f"""
        <tr>
          <td style='padding:9px 12px; border-bottom:1px solid #e2e8f0; font-size:13px;'>
            <a href='{link}' style='color:#1e293b; text-decoration:none; font-weight:600;' target='_blank'>{title}</a>
          </td>
          <td style='padding:9px 12px; border-bottom:1px solid #e2e8f0; font-size:12px; color:#64748b; white-space:nowrap;'>{pub_date}</td>
          <td style='padding:9px 12px; border-bottom:1px solid #e2e8f0; font-size:11px; text-align:right;'>
            <span style='background:#ecfdf5; color:#047857; padding:2px 7px; border-radius:4px; font-weight:600;'>Published Live</span>
          </td>
        </tr>
        """

    # Recently indexed articles
    recent_indexed = []
    for b in post_blogs:
        f_idx = b.get("first_indexed_date")
        if f_idx and f_idx not in ["Not Indexed Yet", "Indexed (Date Pending)"]:
            recent_indexed.append(b)
    recent_indexed.sort(key=lambda x: x.get("raw_date", ""), reverse=True)
    top_indexed = recent_indexed[:8]
    
    # HTML Table for 3W volume
    w_rows = ""
    for w in weeks_3w:
        badge = " <span style='background:#4f46e5; color:#fff; font-size:10px; padding:1px 5px; border-radius:3px;'>Now</span>" if w["is_current"] else ""
        w_rows += f"""
        <tr>
          <td style='padding:8px 10px; border-bottom:1px solid #e2e8f0; font-size:13px;'>{w['label']}{badge}</td>
          <td style='padding:8px 10px; border-bottom:1px solid #e2e8f0; font-size:13px; font-weight:600; text-align:right;'>{w['count']} blogs{(" <span style='color:#64748b; font-weight:500; font-size:12px;'>(" + w['note'] + ")</span>") if w.get('note') else ''}</td>
        </tr>
        """
        
    # HTML Table for top recently indexed
    idx_rows = ""
    for b in top_indexed:
        title = b.get("title", "")[:50]
        link = b.get("link", "#")
        f_idx = b.get("first_indexed_date", "")
        imp = b.get("impressions", 0)
        clicks = b.get("clicks", 0)
        idx_rows += f"""
        <tr>
          <td style='padding:8px 10px; border-bottom:1px solid #e2e8f0; font-size:13px;'><a href='{link}' style='color:#2563eb; text-decoration:none; font-weight:500;'>{title}</a></td>
          <td style='padding:8px 10px; border-bottom:1px solid #e2e8f0; font-size:12px; color:#64748b; white-space:nowrap;'>{f_idx}</td>
          <td style='padding:8px 10px; border-bottom:1px solid #e2e8f0; font-size:13px; text-align:right; font-weight:600;'>{imp:,}</td>
          <td style='padding:8px 10px; border-bottom:1px solid #e2e8f0; font-size:13px; text-align:right; font-weight:600; color:#16a34a;'>{clicks:,}</td>
        </tr>
        """

    # Refreshed festival pages this week, grouped, for the card note and their own table
    cw = next((w for w in weeks_3w if w["is_current"]), None)
    refreshed_week = [r for r in refreshed_all if cw and cw["start"] <= datetime.strptime(r["date"][:10], "%Y-%m-%d").date() <= cw["end"]]
    refreshed_card_note = (f'<div style="font-size: 10px; color: #64748b; font-weight: 600; margin-bottom: 2px;">{extra_this_week}</div>'
                           if extra_this_week else "")
    groups = {}
    for r in refreshed_week:
        groups.setdefault(r.get("group", "Other"), []).append(r)
    refreshed_rows = ""
    for g, rows in groups.items():
        links = ", ".join(f"<a href='{r.get('link', '#')}' style='color:#1e293b; text-decoration:none;' target='_blank'>{r.get('title', '')}</a>" for r in rows[:3])
        more = f" <span style='color:#64748b;'>+{len(rows) - 3} more</span>" if len(rows) > 3 else ""
        refreshed_rows += f"""
        <tr>
          <td style='padding:8px 10px; border-bottom:1px solid #e2e8f0; font-size:13px; font-weight:600; vertical-align:top; white-space:nowrap;'>{g}</td>
          <td style='padding:8px 10px; border-bottom:1px solid #e2e8f0; font-size:12px; color:#334155;'>{links}{more}</td>
          <td style='padding:8px 10px; border-bottom:1px solid #e2e8f0; font-size:13px; font-weight:600; text-align:right; vertical-align:top;'>{len(rows)}</td>
        </tr>
        """
    refreshed_section = "" if not refreshed_week else f"""
          <!-- Festival pages refreshed this week -->
          <h2 style="font-size: 14px; font-weight: 700; margin: 0 0 10px 0; color: #0f172a; text-transform: uppercase; letter-spacing: 0.5px;">🔁 Pages Refreshed This Week ({len(refreshed_week)})</h2>
          <div style="font-size: 11px; color: #64748b; margin: -4px 0 8px 0;">Pages that already rank, rewritten and expanded (new sections for the keywords they rank for, verified dates and facts, duplicates merged in). Each counts as a blog written this week.</div>
          <table style="width: 100%; border-collapse: collapse; margin-bottom: 24px; border: 1px solid #e2e8f0; border-radius: 8px;">
            <thead>
              <tr style="background: #f8fafc;">
                <th style="padding: 8px 10px; text-align: left; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Group</th>
                <th style="padding: 8px 10px; text-align: left; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Pages</th>
                <th style="padding: 8px 10px; text-align: right; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Count</th>
              </tr>
            </thead>
            <tbody>
              {refreshed_rows}
            </tbody>
          </table>
"""

    strat_rate = new_strat.get("indexing_rate", 0)
    overall_rate = overall.get("indexing_rate", 0)

    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head>
      <meta charset="utf-8">
      <title>BlueStone SEO &amp; GEO Daily Report 🔍 - {report_date}</title>
    </head>
    <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f1f5f9; margin: 0; padding: 24px; color: #1e293b;">
      <div style="max-width: 680px; margin: 0 auto; background: #ffffff; border-radius: 14px; overflow: hidden; box-shadow: 0 4px 20px rgba(0,0,0,0.08); border: 1px solid #e2e8f0;">
        
        <!-- Header -->
        <div style="background: #001E38; padding: 26px 32px; color: #ffffff;">
          <h1 style="margin: 0 0 6px 0; font-size: 24px; font-weight: 800; letter-spacing: -0.5px;">BlueStone SEO &amp; GEO Daily Report 🔍 - {report_date}</h1>
          <p style="margin: 0; font-size: 13px; color: #cbd5e1;">Live Data Sync: <strong>{generated_at}</strong></p>
        </div>


        <div style="padding: 24px 30px;">
          
          <!-- Exactly 3 KPI Cards -->
          <div style="display: table; width: 100%; margin-bottom: 24px;">
            <!-- Card 1: Last 30 Days Clicks -->
            <div style="display: table-cell; width: 33.3%; padding-right: 8px;">
              <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 12px; padding: 16px 12px; text-align: center;">
                <div style="font-size: 10px; text-transform: uppercase; color: #4338ca; font-weight: 700; letter-spacing: 0.5px;">Last 30 Days Clicks</div>
                <div style="font-size: 9px; color: #94a3b8;">{gsc_period}</div>
                <div style="font-size: 24px; font-weight: 800; color: #4f46e5; margin: 6px 0 2px 0;">{overall_clicks:,}</div>
                <div style="font-size: 11px; color: #16a34a; font-weight: 700;">{overall_ctr}% CTR <span style="color:#64748b; font-weight:500;">({new_strat.get('total_clicks', 0):,} Strategy)</span></div>
              </div>
            </div>
            <!-- Card 2: Last 30 Days Impressions -->
            <div style="display: table-cell; width: 33.3%; padding-right: 4px; padding-left: 4px;">
              <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 12px; padding: 16px 12px; text-align: center;">
                <div style="font-size: 10px; text-transform: uppercase; color: #0369a1; font-weight: 700; letter-spacing: 0.5px;">Last 30 Days Imp.</div>
                <div style="font-size: 9px; color: #94a3b8;">{gsc_period}</div>
                <div style="font-size: 24px; font-weight: 800; color: #0284c7; margin: 6px 0 2px 0;">{overall_imp:,}</div>
                <div style="font-size: 11px; color: #0284c7; font-weight: 700;">Avg Pos: {overall_pos} <span style="color:#64748b; font-weight:500;">({new_strat.get('total_impressions', 0):,} Strategy)</span></div>
              </div>
            </div>
            <!-- Card 3: This Week's Published Progress (Target 100) -->
            <div style="display: table-cell; width: 33.4%; padding-left: 8px;">
              <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 12px; padding: 14px 12px; text-align: center;">
                <div style="font-size: 10px; text-transform: uppercase; color: #047857; font-weight: 700; letter-spacing: 0.5px;">This Week's Target ({weekly_target})</div>
                <div style="font-size: 9px; color: #94a3b8;">{week_period}</div>
                <div style="font-size: 22px; font-weight: 800; color: #059669; margin: 4px 0 4px 0;">{published_this_week} / {weekly_target} <span style="font-size: 13px; color: #64748b; font-weight: 600;">Blogs</span></div>{refreshed_card_note}
                <!-- Clean Progress Bar -->
                <div style="background: #e2e8f0; border-radius: 6px; height: 8px; overflow: hidden; margin: 6px 0 5px 0;">
                  <div style="background: linear-gradient(90deg, #10b981 0%, #059669 100%); height: 100%; width: {max(target_pct, 4)}%; border-radius: 6px;"></div>
                </div>
                <div style="font-size: 10px; color: #64748b; font-weight: 600;">{target_pct}% Target Reached • {remaining_blogs} To Go</div>
              </div>
            </div>
          </div>

          <!-- Visual Indexing Progress Meter -->
          <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 12px 16px; margin-bottom: 24px;">
            <div style="display: table; width: 100%; margin-bottom: 6px;">
              <div style="display: table-cell; font-size: 12px; font-weight: 600; color: #334155;">Post-July 16 Strategy Indexing Progress (700+ Milestone)</div>
              <div style="display: table-cell; text-align: right; font-size: 12px; font-weight: 700; color: #16a34a;">{new_strat.get('indexed_count', 0)} of {new_strat.get('count', 0)} ({strat_rate}%)</div>
            </div>
            <div style="background: #e2e8f0; border-radius: 6px; height: 10px; overflow: hidden;">
              <div style="background: linear-gradient(90deg, #10b981 0%, #059669 100%); height: 100%; width: {strat_rate}%; border-radius: 6px;"></div>
            </div>
          </div>

          <!-- GRAPH 1: 6-Month Organic Clicks -->
          <div style="margin-bottom: 26px;">
            <div style="display: table; width: 100%; margin-bottom: 8px;">
              <div style="display: table-cell; font-size: 13px; font-weight: 700; color: #0f172a; text-transform: uppercase; letter-spacing: 0.5px;">📈 Organic Clicks Trend (Last 6 Months)</div>
              <div style="display: table-cell; text-align: right; font-size: 11px; color: #4f46e5; font-weight: 600;">High-Intent Search Traffic</div>
            </div>
            <div style="background: #ffffff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 10px; text-align: center; box-shadow: 0 1px 3px rgba(0,0,0,0.04);">
              <img src="{clicks_chart_url}" alt="Monthly Organic Clicks (Last 6 Months)" style="width: 100%; max-width: 620px; height: auto; border-radius: 6px; display: block; margin: 0 auto;" />
            </div>
          </div>

          <!-- GRAPH 2: 6-Month Organic Impressions -->
          <div style="margin-bottom: 26px;">
            <div style="display: table; width: 100%; margin-bottom: 8px;">
              <div style="display: table-cell; font-size: 13px; font-weight: 700; color: #0f172a; text-transform: uppercase; letter-spacing: 0.5px;">👁️ Organic Impressions Trend (Last 6 Months)</div>
              <div style="display: table-cell; text-align: right; font-size: 11px; color: #0284c7; font-weight: 600;">Brand & Keyword Visibility</div>
            </div>
            <div style="background: #ffffff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 10px; text-align: center; box-shadow: 0 1px 3px rgba(0,0,0,0.04);">
              <img src="{imp_chart_url}" alt="Monthly Organic Impressions (Last 6 Months)" style="width: 100%; max-width: 620px; height: auto; border-radius: 6px; display: block; margin: 0 auto;" />
            </div>
          </div>

          <!-- Integrated GA4 & Blog-to-Store Product Tracking Data -->
          <div style="background: #ffffff; border: 1px solid #cbd5e1; border-radius: 12px; padding: 18px 20px; margin-bottom: 26px; box-shadow: 0 1px 3px rgba(0,0,0,0.04);">
            <div style="display: table; width: 100%; margin-bottom: 6px;">
              <div style="display: table-cell; font-size: 13px; font-weight: 700; color: #0f172a; text-transform: uppercase; letter-spacing: 0.5px;">🛍️ Blog → BlueStone Store Landings (Commercial Attribution)</div>
              <div style="display: table-cell; text-align: right; font-size: 11px; color: #16a34a; font-weight: 600;">● Live GA4 • {ga4_period}</div>
            </div>
            <div style="font-size: 12px; color: #64748b; margin-bottom: 14px;">
              Visits from <strong>{ga4_period}</strong> by <strong>blog.bluestone.com</strong> readers who clicked through to <strong>bluestone.com</strong> product display pages (PDPs) &amp; curated collections.
            </div>
            
            <!-- Quick metrics row -->
            <div style="display: table; width: 100%; background: #f8fafc; border-radius: 8px; padding: 10px 14px; margin-bottom: 12px; border: 1px solid #e2e8f0;">
              <div style="display: table-cell; width: 25%; text-align: center;">
                <div style="font-size: 10px; color: #64748b; text-transform: uppercase; font-weight: 700;">Blog → Store Visits</div>
                <div style="font-size: 17px; font-weight: 800; color: #4f46e5; margin-top: 2px;">{ga4_summary.get('total_blog_sessions', 0):,}</div>
                <div style="font-size: 9px; color: #94a3b8; margin-top: 2px;">Visits that came from the blog</div>
              </div>
              <div style="display: table-cell; width: 25%; text-align: center; border-left: 1px solid #e2e8f0;">
                <div style="font-size: 10px; color: #64748b; text-transform: uppercase; font-weight: 700;">Store Visitors</div>
                <div style="font-size: 17px; font-weight: 800; color: #0f172a; margin-top: 2px;">{ga4_summary.get('unique_shoppers', ga4_summary.get('total_blog_sessions', 0)):,}</div>
                <div style="font-size: 9px; color: #94a3b8; margin-top: 2px;">Unique people</div>
              </div>
              <div style="display: table-cell; width: 25%; text-align: center; border-left: 1px solid #e2e8f0;">
                <div style="font-size: 10px; color: #64748b; text-transform: uppercase; font-weight: 700;">Store Eng. Rate</div>
                <div style="font-size: 17px; font-weight: 800; color: #16a34a; margin-top: 2px;">{ga4_summary.get('avg_engagement_rate', '0%')}</div>
                <div style="font-size: 9px; color: #94a3b8; margin-top: 2px;">Engaged visits ÷ visits</div>
              </div>
              <div style="display: table-cell; width: 25%; text-align: center; border-left: 1px solid #e2e8f0;">
                <div style="font-size: 10px; color: #64748b; text-transform: uppercase; font-weight: 700;">Key Events</div>
                <div style="font-size: 17px; font-weight: 800; color: #d97706; margin-top: 2px;">{ga4_summary.get('assisted_add_to_carts', 0)}</div>
                <div style="font-size: 9px; color: #94a3b8; margin-top: 2px;">Product views + visit starts</div>
              </div>
            </div>

            <!-- Explanatory note on definitions -->
            <div style="background: #f8fafc; border-left: 3px solid #3b82f6; padding: 8px 12px; border-radius: 6px; font-size: 11px; color: #475569; line-height: 1.4; margin-bottom: 14px;">
              <strong>ℹ️ What these mean ({ga4_period}):</strong><br/>
              • <strong>Store Visitors:</strong> unique people who reached bluestone.com from the blog. These are browsers, not orders.<br/>
              • <strong>Key Events:</strong> the events marked as key events in GA4 for this property: product page views (<em>product_display</em>) and visit starts (<em>session_start</em>). Not sales.
            </div>

            <!-- UTM Table -->
            <table style="width: 100%; border-collapse: collapse; border: 1px solid #e2e8f0; border-radius: 8px; overflow: hidden;">
              <thead>
                <tr style="background: #f1f5f9;">
                  <th style="padding: 8px 10px; text-align: left; font-size: 10px; text-transform: uppercase; color: #64748b;">Product / Page on BlueStone.com</th>
                  <th style="padding: 8px 10px; text-align: left; font-size: 10px; text-transform: uppercase; color: #64748b;">Design Category</th>
                  <th style="padding: 8px 10px; text-align: right; font-size: 10px; text-transform: uppercase; color: #64748b;">Visits</th>
                  <th style="padding: 8px 10px; text-align: right; font-size: 10px; text-transform: uppercase; color: #64748b;">Visitors</th>
                  <th style="padding: 8px 10px; text-align: right; font-size: 10px; text-transform: uppercase; color: #64748b;">Key Events</th>
                </tr>
              </thead>
              <tbody>
                {ga4_campaign_rows}
              </tbody>
            </table>
            <div style="font-size: 11px; color: #94a3b8; margin-top: 8px; text-align: right;">
              Tracking Source: {ga4_data.get('source')} (Referral &amp; UTM attribution • {ga4_period})
            </div>
          </div>

          <!-- Strategy Pivot Table -->
          <h2 style="font-size: 14px; font-weight: 700; margin: 0 0 10px 0; color: #0f172a; text-transform: uppercase; letter-spacing: 0.5px;">📊 Strategy Pivot Performance Breakdown</h2>
          <div style="font-size: 11px; color: #64748b; margin: -4px 0 8px 0;">New Strategy = posts published on or after {pivot_label}. Clicks and rank: {gsc_period}. Indexed: ever shown in Google results, as of today.</div>
          <table style="width: 100%; border-collapse: collapse; margin-bottom: 24px; border: 1px solid #e2e8f0; border-radius: 8px; overflow: hidden;">
            <thead>
              <tr style="background: #f8fafc;">
                <th style="padding: 8px 10px; text-align: left; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Cohort</th>
                <th style="padding: 8px 10px; text-align: right; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Published</th>
                <th style="padding: 8px 10px; text-align: right; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Indexed</th>
                <th style="padding: 8px 10px; text-align: right; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Index Rate</th>
                <th style="padding: 8px 10px; text-align: right; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Clicks (30d)</th>
                <th style="padding: 8px 10px; text-align: right; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Avg Rank</th>
              </tr>
            </thead>
            <tbody>
              <tr style="background: rgba(79, 70, 229, 0.04); font-weight: 600;">
                <td style="padding: 8px 10px; border-bottom: 1px solid #e2e8f0; font-size: 13px; color: #4338ca;">New Strategy (Post-July 16)</td>
                <td style="padding: 8px 10px; border-bottom: 1px solid #e2e8f0; font-size: 13px; text-align: right;">{new_strat.get('count', 0):,}</td>
                <td style="padding: 8px 10px; border-bottom: 1px solid #e2e8f0; font-size: 13px; text-align: right;">{new_strat.get('indexed_count', 0):,}</td>
                <td style="padding: 8px 10px; border-bottom: 1px solid #e2e8f0; font-size: 13px; text-align: right; color: #16a34a;">{strat_rate}%</td>
                <td style="padding: 8px 10px; border-bottom: 1px solid #e2e8f0; font-size: 13px; text-align: right; color: #4f46e5;">{new_strat.get('total_clicks', 0):,}</td>
                <td style="padding: 8px 10px; border-bottom: 1px solid #e2e8f0; font-size: 13px; text-align: right;">{new_strat.get('avg_position', 0)}</td>
              </tr>
              <tr>
                <td style="padding: 8px 10px; border-bottom: 1px solid #e2e8f0; font-size: 13px; color: #64748b;">Legacy Strategy (Pre-July 16)</td>
                <td style="padding: 8px 10px; border-bottom: 1px solid #e2e8f0; font-size: 13px; text-align: right;">{leg_strat.get('count', 0):,}</td>
                <td style="padding: 8px 10px; border-bottom: 1px solid #e2e8f0; font-size: 13px; text-align: right;">{leg_strat.get('indexed_count', 0):,}</td>
                <td style="padding: 8px 10px; border-bottom: 1px solid #e2e8f0; font-size: 13px; text-align: right;">{leg_strat.get('indexing_rate', 0)}%</td>
                <td style="padding: 8px 10px; border-bottom: 1px solid #e2e8f0; font-size: 13px; text-align: right;">{leg_strat.get('total_clicks', 0):,}</td>
                <td style="padding: 8px 10px; border-bottom: 1px solid #e2e8f0; font-size: 13px; text-align: right;">{leg_strat.get('avg_position', 0)}</td>
              </tr>
              <tr style="background: #f8fafc; font-weight: 700;">
                <td style="padding: 8px 10px; font-size: 13px;">Total Site Portfolio</td>
                <td style="padding: 8px 10px; font-size: 13px; text-align: right;">{overall.get('count', 0):,}</td>
                <td style="padding: 8px 10px; font-size: 13px; text-align: right;">{overall.get('indexed_count', 0):,}</td>
                <td style="padding: 8px 10px; font-size: 13px; text-align: right;">{overall_rate}%</td>
                <td style="padding: 8px 10px; font-size: 13px; text-align: right;">{overall.get('total_clicks', 0):,}</td>
                <td style="padding: 8px 10px; font-size: 13px; text-align: right;">{overall.get('avg_position', 0)}</td>
              </tr>
            </tbody>
          </table>

          <!-- 3-Week Publish Volume -->
          <h2 style="font-size: 14px; font-weight: 700; margin: 0 0 10px 0; color: #0f172a; text-transform: uppercase; letter-spacing: 0.5px;">📅 Publish Volume (Last 3 Weeks)</h2>
          <div style="font-size: 11px; color: #64748b; margin: -4px 0 8px 0;">Monday–Sunday weeks, by WordPress publish date, plus pages refreshed and gold rate pages that went live that week.</div>
          <table style="width: 100%; border-collapse: collapse; margin-bottom: 24px; border: 1px solid #e2e8f0; border-radius: 8px;">
            <thead>
              <tr style="background: #f8fafc;">
                <th style="padding: 8px 10px; text-align: left; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Week Range</th>
                <th style="padding: 8px 10px; text-align: right; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Articles Published</th>
              </tr>
            </thead>
            <tbody>
              {w_rows}
            </tbody>
          </table>

{refreshed_section}
          <!-- Latest 6 Published Articles -->
          <h2 style="font-size: 14px; font-weight: 700; margin: 0 0 10px 0; color: #0f172a; text-transform: uppercase; letter-spacing: 0.5px;">✍️ Latest Published Articles (Newest 6)</h2>
          <table style="width: 100%; border-collapse: collapse; margin-bottom: 24px; border: 1px solid #e2e8f0; border-radius: 8px; overflow: hidden;">
            <thead>
              <tr style="background: #f8fafc;">
                <th style="padding: 8px 10px; text-align: left; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Article Title</th>
                <th style="padding: 8px 10px; text-align: left; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Date</th>
                <th style="padding: 8px 10px; text-align: right; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Status</th>
              </tr>
            </thead>
            <tbody>
              {recent_published_rows}
            </tbody>
          </table>

          <!-- Recently Indexed Articles -->
          <h2 style="font-size: 14px; font-weight: 700; margin: 0 0 10px 0; color: #0f172a; text-transform: uppercase; letter-spacing: 0.5px;">🔍 Top Recently Indexed Strategy Articles</h2>
          <div style="font-size: 11px; color: #64748b; margin: -4px 0 8px 0;">First indexed = first day the article appeared in Google results. Impressions and clicks: {gsc_period}.</div>
          <table style="width: 100%; border-collapse: collapse; margin-bottom: 24px; border: 1px solid #e2e8f0; border-radius: 8px;">
            <thead>
              <tr style="background: #f8fafc;">
                <th style="padding: 8px 10px; text-align: left; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Article Title</th>
                <th style="padding: 8px 10px; text-align: left; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">First Indexed</th>
                <th style="padding: 8px 10px; text-align: right; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Impressions</th>
                <th style="padding: 8px 10px; text-align: right; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Clicks</th>
              </tr>
            </thead>
            <tbody>
              {idx_rows}
            </tbody>
          </table>

          <!-- Footer button -->
          <!-- Metric definitions & timeline -->
          <h2 style="font-size: 14px; font-weight: 700; margin: 0 0 10px 0; color: #0f172a; text-transform: uppercase; letter-spacing: 0.5px;">📖 Metric Definitions &amp; Timeline</h2>
          <table style="width: 100%; border-collapse: collapse; margin-bottom: 24px; border: 1px solid #e2e8f0;">
            <thead>
              <tr style="background: #f8fafc;">
                <th style="padding: 8px 10px; text-align: left; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Metric</th>
                <th style="padding: 8px 10px; text-align: left; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">What it means</th>
                <th style="padding: 8px 10px; text-align: left; font-size: 11px; text-transform: uppercase; color: #64748b; border-bottom: 1px solid #cbd5e1;">Period</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; font-weight: 700; color: #0f172a; vertical-align: top; white-space: nowrap;">Clicks</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; color: #334155; vertical-align: top;">Times someone clicked a blog.bluestone.com article in Google Search results (Google Search Console).</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 11px; color: #64748b; vertical-align: top; white-space: nowrap;">{gsc_period}</td>
              </tr>
              <tr>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; font-weight: 700; color: #0f172a; vertical-align: top; white-space: nowrap;">Impressions</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; color: #334155; vertical-align: top;">Times a blog article was shown in Google Search results.</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 11px; color: #64748b; vertical-align: top; white-space: nowrap;">{gsc_period}</td>
              </tr>
              <tr>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; font-weight: 700; color: #0f172a; vertical-align: top; white-space: nowrap;">CTR</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; color: #334155; vertical-align: top;">Clicks ÷ impressions, across all blog articles.</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 11px; color: #64748b; vertical-align: top; white-space: nowrap;">{gsc_period}</td>
              </tr>
              <tr>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; font-weight: 700; color: #0f172a; vertical-align: top; white-space: nowrap;">Avg position / rank</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; color: #334155; vertical-align: top;">Average Google ranking of each article, averaged across articles. 1 is the top result; lower is better.</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 11px; color: #64748b; vertical-align: top; white-space: nowrap;">{gsc_period}</td>
              </tr>
              <tr>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; font-weight: 700; color: #0f172a; vertical-align: top; white-space: nowrap;">Strategy vs legacy</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; color: #334155; vertical-align: top;">Strategy = posts published on or after {pivot_label}; legacy = posts published before it.</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 11px; color: #64748b; vertical-align: top; white-space: nowrap;">By publish date</td>
              </tr>
              <tr>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; font-weight: 700; color: #0f172a; vertical-align: top; white-space: nowrap;">Weekly target</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; color: #334155; vertical-align: top;">Blog posts published on WordPress this week, plus pages refreshed and expanded this week and gold rate pages that went live this week, against a target of {weekly_target}.</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 11px; color: #64748b; vertical-align: top; white-space: nowrap;">{week_period}</td>
              </tr>
              <tr>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; font-weight: 700; color: #0f172a; vertical-align: top; white-space: nowrap;">Indexed / indexing rate</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; color: #334155; vertical-align: top;">A post counts as indexed once it has appeared in Google results at least once. The count never goes down. Rate = indexed ÷ published.</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 11px; color: #64748b; vertical-align: top; white-space: nowrap;">Since {pivot_label}, as of today</td>
              </tr>
              <tr>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; font-weight: 700; color: #0f172a; vertical-align: top; white-space: nowrap;">Blog → store visits</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; color: #334155; vertical-align: top;">Visits to bluestone.com that came from the blog (GA4 sessions with a blog.bluestone.com referrer or a blog source).</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 11px; color: #64748b; vertical-align: top; white-space: nowrap;">{ga4_period}</td>
              </tr>
              <tr>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; font-weight: 700; color: #0f172a; vertical-align: top; white-space: nowrap;">Store visitors</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; color: #334155; vertical-align: top;">Unique people behind those visits.</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 11px; color: #64748b; vertical-align: top; white-space: nowrap;">{ga4_period}</td>
              </tr>
              <tr>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; font-weight: 700; color: #0f172a; vertical-align: top; white-space: nowrap;">Store engagement rate</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; color: #334155; vertical-align: top;">Engaged visits ÷ visits. GA4 counts a visit as engaged if it lasts 10+ seconds, views 2+ pages, or has a key event.</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 11px; color: #64748b; vertical-align: top; white-space: nowrap;">{ga4_period}</td>
              </tr>
              <tr>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; font-weight: 700; color: #0f172a; vertical-align: top; white-space: nowrap;">Key events</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; color: #334155; vertical-align: top;">GA4 key events from those visits: product page views and visit starts. Not sales.</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 11px; color: #64748b; vertical-align: top; white-space: nowrap;">{ga4_period}</td>
              </tr>
              <tr>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; font-weight: 700; color: #0f172a; vertical-align: top; white-space: nowrap;">Monthly charts</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 12px; color: #334155; vertical-align: top;">Google Search clicks and impressions per calendar month. The current month is still in progress.</td>
                <td style="padding: 7px 10px; border-bottom: 1px solid #e2e8f0; font-size: 11px; color: #64748b; vertical-align: top; white-space: nowrap;">Last 6 months</td>
              </tr>
            </tbody>
          </table>

          <div style="text-align: center; padding: 18px 0 8px 0;">
            <a href="https://kingvikasindoria.github.io/bluestone-seo-handoff/" style="display: inline-block; background: #4f46e5; color: #ffffff; text-decoration: none; padding: 12px 28px; border-radius: 8px; font-size: 14px; font-weight: 700; box-shadow: 0 4px 10px rgba(79,70,229,0.35);">Open Live SEO Dashboard →</a>
          </div>

        </div>

        <!-- Footer -->
        <div style="background: #f8fafc; padding: 16px 30px; text-align: center; font-size: 12px; color: #64748b; border-top: 1px solid #e2e8f0;">
          BlueStone SEO Automation Pipeline • Generated automatically from Google Search Console & WordPress API
        </div>

      </div>
    </body>
    </html>
    """

    plain_content = f"""
BlueStone SEO & GEO Daily Report 🔍 - {report_date}
Generated: {generated_at}
Live Dashboard: https://kingvikasindoria.github.io/bluestone-seo-handoff/

Key Metrics:
- Blog Clicks (30d): {overall_clicks:,} ({overall_ctr}% CTR) • {new_strat.get('total_clicks', 0):,} Strategy
- Blog Impressions (30d): {overall_imp:,} (Avg Pos: {overall_pos}) • {new_strat.get('total_impressions', 0):,} Strategy
- This Week's Target: {published_this_week} / {weekly_target} Blogs ({target_pct}% of Target, {remaining_blogs} remaining){f" - {extra_this_week}" if extra_this_week else ""}
- Strategy Indexing Progress: {strat_rate}% ({new_strat.get('indexed_count', 0)}/{new_strat.get('count', 0)})

GA4 Blog -> Store ({ga4_period}):
- Blog -> Store Visits: {ga4_summary.get('total_blog_sessions', 0):,}
- Store Visitors: {ga4_summary.get('unique_shoppers', ga4_summary.get('total_blog_sessions', 0)):,} (unique people - browsers, not orders)
- Store Engagement Rate: {ga4_summary.get('avg_engagement_rate', '0%')}
- Key Events: {ga4_summary.get('assisted_add_to_carts', 0)} (product page views + visit starts - not sales)

""" + (f"Pages Refreshed This Week ({len(refreshed_week)}, counted above):\n" + "\n".join(f"- {g}: {len(rows)}" for g, rows in groups.items()) + "\n\n" if refreshed_week else "") + """Latest Published Articles (Newest 6):
""" + "\n".join([f"- [Refreshed] {r.get('title')} ({r.get('date', '')[:10]})" for r in recent_refreshed] + [f"- {b.get('title')} ({b.get('published_date', '')})" for b in recent_published]) + f"""

Metric Definitions & Timeline:
- Clicks: Times someone clicked a blog.bluestone.com article in Google Search results (Google Search Console). [{gsc_period}]
- Impressions: Times a blog article was shown in Google Search results. [{gsc_period}]
- CTR: Clicks ÷ impressions, across all blog articles. [{gsc_period}]
- Avg position / rank: Average Google ranking of each article, averaged across articles. 1 is the top result; lower is better. [{gsc_period}]
- Strategy vs legacy: Strategy = posts published on or after {pivot_label}; legacy = posts published before it. [By publish date]
- Weekly target: Blog posts published on WordPress this week, plus pages refreshed and expanded this week and gold rate pages that went live this week, against a target of {weekly_target}. [{week_period}]
- Indexed / indexing rate: A post counts as indexed once it has appeared in Google results at least once. The count never goes down. Rate = indexed ÷ published. [Since {pivot_label}, as of today]
- Blog → store visits: Visits to bluestone.com that came from the blog (GA4 sessions with a blog.bluestone.com referrer or a blog source). [{ga4_period}]
- Store visitors: Unique people behind those visits. [{ga4_period}]
- Store engagement rate: Engaged visits ÷ visits. GA4 counts a visit as engaged if it lasts 10+ seconds, views 2+ pages, or has a key event. [{ga4_period}]
- Key events: GA4 key events from those visits: product page views and visit starts. Not sales. [{ga4_period}]
- Monthly charts: Google Search clicks and impressions per calendar month. The current month is still in progress. [Last 6 months]

Charts Included:
1. Monthly Organic Clicks (Last 6 Months)
2. Monthly Organic Impressions (Last 6 Months)
"""

    # AI Overview block: Semrush monthly history in ai_overviews.json, charted from AIO_CHART_START
    AIO_CHART_START = "2026-03"
    aio_html, aio_text = "", ""
    try:
        with open(SCRIPT_DIR.parent / "ai_overviews.json", "r", encoding="utf-8") as f:
            aio = json.load(f)
    except FileNotFoundError:
        aio = None
    if aio and aio.get("monthly"):
        hist = [m for m in sorted(aio["monthly"], key=lambda m: m["month"]) if m["month"] >= AIO_CHART_START]
        labels = [datetime.strptime(m["month"], "%Y-%m").strftime("%b %y") for m in hist]
        last, first = hist[-1], hist[0]
        last_label = datetime.strptime(last["month"], "%Y-%m").strftime("%b %Y")
        aio_chart_url = create_quickchart_url({
            "type": "line",
            "data": {
                "labels": labels,
                "datasets": [
                    {"label": "Times an AI Overview cites the blog", "data": [m["cited"] for m in hist], "yAxisID": "y1",
                     "borderColor": "#4f46e5", "backgroundColor": "rgba(79,70,229,0.10)", "fill": True, "borderWidth": 3, "pointRadius": 3, "lineTension": 0.3},
                    {"label": "Blog keywords that show an AI Overview", "data": [m["aio_keywords"] for m in hist], "yAxisID": "y2",
                     "borderColor": "#f59e0b", "fill": False, "borderWidth": 2, "borderDash": [5, 4], "pointRadius": 2, "lineTension": 0.3}
                ]
            },
            "options": {
                "legend": {"position": "bottom", "labels": {"fontColor": "#334155", "boxWidth": 14}},
                "scales": {
                    "xAxes": [{"ticks": {"fontColor": "#64748b"}, "gridLines": {"display": False}}],
                    "yAxes": [
                        {"id": "y1", "position": "left", "ticks": {"beginAtZero": True, "fontColor": "#4f46e5"}, "gridLines": {"color": "#f1f5f9"},
                         "scaleLabel": {"display": True, "labelString": "Citations", "fontColor": "#4f46e5"}},
                        {"id": "y2", "position": "right", "ticks": {"beginAtZero": True, "fontColor": "#b45309"}, "gridLines": {"display": False},
                         "scaleLabel": {"display": True, "labelString": "Keywords", "fontColor": "#b45309"}}
                    ]
                }
            }
        }, width=620, height=300)
        aio_html = f"""<!-- Weekly AI Overviews -->
          <div style="display: table; width: 100%; margin-bottom: 8px;">
            <div style="display: table-cell; font-size: 13px; font-weight: 700; color: #0f172a; text-transform: uppercase; letter-spacing: 0.5px;">🤖 Google AI Overviews Trend (Since {datetime.strptime(AIO_CHART_START, '%Y-%m'):%B %Y})</div>
            <div style="display: table-cell; text-align: right; font-size: 11px; color: #4f46e5; font-weight: 600;">Semrush • Google India</div>
          </div>
          <div style="font-size: 12px; color: #64748b; margin: 0 0 8px 0;">{last_label}: AI Overviews cited the blog <strong style="color:#0f172a;">{last['cited']:,}</strong> times; <strong style="color:#0f172a;">{last['aio_keywords']:,}</strong> blog keywords show an AI Overview (from {first['aio_keywords']:,} in {labels[0]}). Monthly figures, latest month Semrush has published.</div>
          <div style="background: #ffffff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 10px; text-align: center; margin-bottom: 26px;">
            <img src="{aio_chart_url}" alt="Google AI Overviews citing the blog, monthly" style="width: 100%; max-width: 620px; height: auto; display: block; margin: 0 auto;" />
          </div>

          """
        html_content = html_content.replace("<!-- GRAPH 2: 6-Month Organic Impressions -->", aio_html + "<!-- GRAPH 2: 6-Month Organic Impressions -->", 1)
        aio_text = f"Google AI Overviews (Semrush, Google India, {last_label}): cited the blog {last['cited']:,} times; {last['aio_keywords']:,} blog keywords show an AI Overview\n" + "\n".join(f"- {l}: {m['cited']:,} citations, {m['aio_keywords']:,} keywords" for l, m in zip(labels, hist)) + "\n\n"
        plain_content = plain_content.replace("Latest Published Articles", aio_text + "Latest Published Articles", 1)

    # Never mail the built-in sample figures as if they were live GA4 data
    if ga4_data.get("status") != "Connected & Live":
        html_content = re.sub(
            r"<!-- Integrated GA4.*?(?=<!-- Weekly AI Overviews -->|<!-- Strategy Pivot Table -->)",
            '<div style="background: #fff7ed; border: 1px solid #fed7aa; border-radius: 12px; padding: 14px 20px; margin-bottom: 26px; font-size: 12px; color: #9a3412;">'
            '🛍️ <strong>Blog → BlueStone Store Landings:</strong> GA4 data could not be fetched today, so this section is left out.</div>\n\n          ',
            html_content, flags=re.S)
        plain_content = re.sub(r"GA4 Blog -> Store \(.*?\n\n", "GA4 Blog -> Store: GA4 data could not be fetched today.\n\n", plain_content, flags=re.S)
    subject = f"BlueStone SEO & GEO Daily Report 🔍 - {report_date}"
    return subject, html_content, plain_content

MAIL_APP_SCRIPT = '''on run argv
  tell application "Mail"
    set m to make new outgoing message with properties {subject:item 1 of argv, content:item 2 of argv, visible:false}
    set html content of m to item 3 of argv
    repeat with i from 4 to count of argv
      tell m to make new to recipient at end of to recipients with properties {address:item i of argv}
    end repeat
    send m
  end tell
end run'''

def send_via_mail_app(subject, html_content, plain_content, recipients):
    """Send through macOS Mail.app (local previews only). Mail.app must be signed in."""
    res = subprocess.run(
        ["osascript", "-e", MAIL_APP_SCRIPT, subject, plain_content, html_content, *recipients],
        capture_output=True, text=True, timeout=120
    )
    if res.returncode != 0:
        print(f"❌ Failed to send via Mail.app: {res.stderr.strip()}")
        return False
    print(f"✅ Daily SEO performance email handed to Mail.app for: {', '.join(recipients)}")
    return True

def write_report_file(subject, html_content, plain_content):
    """Write the report for the Apps Script mailer to collect as a GitHub Actions artifact."""
    out_dir = SCRIPT_DIR.parent / "email_out"
    out_dir.mkdir(exist_ok=True)
    with open(out_dir / "report.json", "w", encoding="utf-8") as f:
        json.dump({"subject": subject, "html": html_content, "text": plain_content}, f, ensure_ascii=False)
    print(f"✅ Daily report written to {out_dir / 'report.json'}")
    return True

def send_email():
    subject, html_content, plain_content = generate_report()

    if os.environ.get("EMAIL_VIA", "").strip() == "artifact":
        return write_report_file(subject, html_content, plain_content)
    
    email_to = os.environ.get("EMAIL_TO", "satyam.kumar3@bluestone.com,vikas.indoria@bluestone.com").strip()
    recipients = [e.strip() for e in email_to.split(",") if e.strip()]
    if not recipients:
        print("⚠️ No valid recipient email addresses specified.")
        return False

    if os.environ.get("EMAIL_VIA", "").strip() == "mail_app":
        return send_via_mail_app(subject, html_content, plain_content, recipients)

    resend_api_key = os.environ.get("RESEND_API_KEY", "").strip()
    resend_success_count = 0
    if resend_api_key:
        print("📡 Sending daily report via Resend API...")
        for recipient in recipients:
            try:
                res = requests.post(
                    "https://api.resend.com/emails",
                    headers={
                        "Authorization": f"Bearer {resend_api_key}",
                        "Content-Type": "application/json"
                    },
                    json={
                        "from": "BlueStone SEO Bot <onboarding@resend.dev>",
                        "to": [recipient],
                        "subject": subject,
                        "html": html_content,
                        "text": plain_content
                    },
                    timeout=15
                )
                if res.status_code in [200, 201]:
                    print(f"✅ Daily SEO performance email successfully sent via Resend to: {recipient}")
                    resend_success_count += 1
                else:
                    print(f"❌ Resend API returned status {res.status_code} for {recipient}: {res.text}")
            except Exception as e:
                print(f"❌ Failed to send via Resend API to {recipient}: {e}")
        if resend_success_count > 0:
            return True

    # Fallback to standard SMTP
    smtp_host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    smtp_port = int(os.environ.get("SMTP_PORT", 465))
    smtp_user = os.environ.get("SMTP_USER", "").strip()
    smtp_pass = os.environ.get("SMTP_PASSWORD", "").strip()
    
    if smtp_user and smtp_pass:
        print("📡 Sending daily report via SMTP...")
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = f"BlueStone SEO Bot <{smtp_user}>"
        msg["To"] = ", ".join(recipients)
        
        part1 = MIMEText(plain_content, "plain", "utf-8")
        part2 = MIMEText(html_content, "html", "utf-8")
        msg.attach(part1)
        msg.attach(part2)
        
        try:
            if smtp_port == 465:
                with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=30) as server:
                    server.login(smtp_user, smtp_pass)
                    server.sendmail(smtp_user, recipients, msg.as_string())
            else:
                with smtplib.SMTP(smtp_host, smtp_port, timeout=30) as server:
                    server.starttls()
                    server.login(smtp_user, smtp_pass)
                    server.sendmail(smtp_user, recipients, msg.as_string())
            print(f"✅ Daily SEO performance email successfully sent via SMTP to: {', '.join(recipients)}")
            return True
        except Exception as e:
            print(f"❌ Failed to send email via SMTP ({smtp_host}:{smtp_port}): {e}")
            return False

    print("⚠️ No email delivery service configured (neither RESEND_API_KEY nor SMTP_USER/SMTP_PASSWORD provided).")
    print(f"\nSubject: {subject}\n")
    print(plain_content)
    return False

if __name__ == "__main__":
    sys.exit(0 if send_email() else 1)
