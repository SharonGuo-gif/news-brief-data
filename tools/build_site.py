# -*- coding: utf-8 -*-
"""把 data/每天获取最新新闻 导出为小程序读取的静态数据：index.json + d/<date>.json + v/*.mp4"""
import json, os, re, shutil, sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_ROOT = os.path.join(ROOT, "data", "每天获取最新新闻")
SITE = ROOT
INDUSTRY_ORDER = ["AI", "财经", "硬件", "广州政策"]
COLORS = {"AI": "#3B6FF5", "财经": "#D9483B", "硬件": "#1F9D6B", "广州政策": "#C08A12"}
SLUG = {"AI": "ai", "财经": "fin", "硬件": "hw", "广州政策": "gz"}
VIDEO_DAYS = 2

def dates():
    out = []
    if not os.path.isdir(OUT_ROOT): return out
    for name in os.listdir(OUT_ROOT):
        if re.match(r"^\d{4}-\d{2}-\d{2}$", name) and any(os.path.exists(os.path.join(OUT_ROOT, name, i, "news.json")) for i in INDUSTRY_ORDER):
            out.append(name)
    return sorted(out, reverse=True)

def read_news(date, industry):
    p = os.path.join(OUT_ROOT, date, industry, "news.json")
    if not os.path.exists(p): return None
    with open(p, "r", encoding="utf-8-sig") as f: return json.load(f)

def fmt_time(iso):
    m = re.match(r"\d{4}-(\d{2}-\d{2})T(\d{2}:\d{2})", iso or "")
    return f"{m.group(1)} {m.group(2)}" if m else (iso or "")

def main():
    ds = dates()
    ddir = os.path.join(SITE, "d"); vdir = os.path.join(SITE, "v")
    os.makedirs(ddir, exist_ok=True); os.makedirs(vdir, exist_ok=True)
    keep_d = {f"{d}.json" for d in ds}
    for fn in os.listdir(ddir):
        if fn not in keep_d: os.remove(os.path.join(ddir, fn))
    keep_v = set()
    for i, date in enumerate(ds):
        inds = []; latest = 0.0
        for ind in INDUSTRY_ORDER:
            data = read_news(date, ind)
            if not data: continue
            try: latest = max(latest, os.path.getmtime(os.path.join(OUT_ROOT, date, ind, "news.json")))
            except OSError: pass
            vrel = ""
            vp = os.path.join(OUT_ROOT, date, ind, "口播视频.mp4")
            if i < VIDEO_DAYS and os.path.exists(vp):
                vn = f"{date}_{SLUG.get(ind,'x')}.mp4"; keep_v.add(vn)
                dst = os.path.join(vdir, vn)
                if not os.path.exists(dst) or os.path.getsize(dst) != os.path.getsize(vp): shutil.copy2(vp, dst)
                vrel = f"v/{vn}"
            inds.append({"industry": ind, "label": data.get("label", ind), "color": COLORS.get(ind, "#888"),
                "count": data.get("count", len(data.get("items", []))), "out_of_window": data.get("out_of_window", False),
                "video": vrel,
                "items": [{"rank": it.get("rank"), "rank_str": f"{int(it.get('rank') or 0):02d}", "title": it.get("title"),
                    "source": it.get("source"), "published_at": fmt_time(it.get("published_at")), "reason": it.get("reason", ""),
                    "is_trend": it.get("is_trend", False), "script": it.get("script", ""), "insight": it.get("insight", ""),
                    "body": it.get("body", ""), "final_score": it.get("final_score", ""), "url": it.get("url", "")}
                    for it in data.get("items", [])]})
        upd = datetime.fromtimestamp(latest).strftime("%Y-%m-%d %H:%M") if latest else datetime.now().strftime("%Y-%m-%d %H:%M")
        day = {"date": date, "update_at": upd, "industries": inds}
        with open(os.path.join(ddir, f"{date}.json"), "w", encoding="utf-8") as f:
            json.dump(day, f, ensure_ascii=False, separators=(",", ":"))
        if i == 0:
            idx = dict(day); idx["dates"] = ds
            with open(os.path.join(SITE, "index.json"), "w", encoding="utf-8") as f:
                json.dump(idx, f, ensure_ascii=False, separators=(",", ":"))
    for fn in os.listdir(vdir):
        if fn not in keep_v: os.remove(os.path.join(vdir, fn))
    print("site built:", len(ds), "days, latest", ds[0] if ds else "-", "videos", len(keep_v))

if __name__ == "__main__":
    main()
