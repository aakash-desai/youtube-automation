"""Views per niche, from the public statistics of every video in the state.

    python src/stats.py            # needs YOUTUBE_API_KEY

Prints one line per video, then a per-niche summary. Median views is the
fair comparison: one lucky Short should not crown a niche, and older
videos have had longer to collect views, so age is shown alongside.
"""

import datetime as dt
import json
import os
import statistics
from collections import defaultdict
from pathlib import Path

import requests

STATE = Path(__file__).resolve().parent.parent / "state" / "published.json"
API = "https://www.googleapis.com/youtube/v3/videos"


def fetch(ids, key):
    out = {}
    for i in range(0, len(ids), 50):
        r = requests.get(API, params={"part": "statistics,snippet,contentDetails",
                                      "id": ",".join(ids[i:i + 50]), "key": key},
                         timeout=30)
        r.raise_for_status()
        for item in r.json().get("items", []):
            s = item["statistics"]
            out[item["id"]] = {
                "views": int(s.get("viewCount", 0)),
                "likes": int(s.get("likeCount", 0)),
                "published": item["snippet"]["publishedAt"][:10],
                "duration": item["contentDetails"]["duration"],
            }
    return out


def main():
    videos = json.loads(STATE.read_text(encoding="utf-8"))["videos"]
    rows = []
    for v in videos:
        kind = v.get("format") or ("animated" if v.get("animated") else "single")
        for vid in [v.get("long"), *v.get("shorts", [])]:
            if vid:
                rows.append({"id": vid, "niche": v["niche"], "format": kind,
                             "title": v.get("title", "")})
    stats = fetch([r["id"] for r in rows], os.environ["YOUTUBE_API_KEY"])
    today = dt.date.today()

    print(f"{'views':>7} {'likes':>5} {'age':>4}  {'niche':<12} {'format':<9} id           title")
    for r in sorted(rows, key=lambda r: -stats.get(r["id"], {}).get("views", -1)):
        s = stats.get(r["id"])
        if not s:
            print(f"{'gone':>7} {'':>5} {'':>4}  {r['niche']:<12} {r['format']:<9} {r['id']}  {r['title'][:60]}")
            continue
        age = (today - dt.date.fromisoformat(s["published"])).days
        r.update(s, age=age)
        print(f"{s['views']:>7} {s['likes']:>5} {age:>3}d  {r['niche']:<12} {r['format']:<9} "
              f"{r['id']}  {r['title'][:60]}")

    for label, field in (("niche", "niche"), ("format", "format")):
        groups = defaultdict(list)
        for r in rows:
            if "views" in r:
                groups[r[field]].append(r)
        print(f"\nby {label}:  videos  median  mean  total  views/day")
        for name, rs in sorted(groups.items(),
                               key=lambda kv: -statistics.median(r["views"] for r in kv[1])):
            views = [r["views"] for r in rs]
            per_day = sum(r["views"] / max(r["age"], 1) for r in rs) / len(rs)
            print(f"  {name:<12} {len(rs):>5} {statistics.median(views):>7.0f} "
                  f"{statistics.mean(views):>5.0f} {sum(views):>6} {per_day:>9.1f}")


if __name__ == "__main__":
    main()
