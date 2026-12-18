# -*- coding: utf-8 -*-
"""只重写全部历史新闻的「这条到底在说什么」为清晰的两段式解读，其他文案与数据不变。"""
import glob
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pipeline"))
import copyfmt  # noqa: E402
import insight  # noqa: E402

DATA_GLOB = os.path.join(ROOT, "data", "每天获取最新新闻", "*", "*", "news.json")


def main():
    files = sorted(glob.glob(DATA_GLOB))
    n = 0
    for path in files:
        industry = os.path.basename(os.path.dirname(path))
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        for it in data.get("items", []):
            plain = insight.make_insight(
                it.get("title", ""), it.get("body") or it.get("summary") or "",
                industry, it.get("source", ""))
            it["insight"] = copyfmt.format_copy(plain, "insight")
            it["insight_format"] = "fact_impact_v2"
            n += 1
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"rewrote insight for {n} items in {len(files)} files")


if __name__ == "__main__":
    main()
