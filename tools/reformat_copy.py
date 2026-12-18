# -*- coding: utf-8 -*-
"""把已有历史新闻的文案全部重排为「分段 + 重点高亮」，并重建小程序静态数据。"""
import glob
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pipeline"))
import copyfmt  # noqa: E402

DATA_GLOB = os.path.join(ROOT, "data", "每天获取最新新闻", "*", "*", "news.json")


def main():
    files = sorted(glob.glob(DATA_GLOB))
    items_n = 0
    for path in files:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        for it in data.get("items", []):
            new = copyfmt.rewrite_item_copy(
                it.get("title", ""), it.get("insight") or "",
                it.get("script") or "", it.get("body") or it.get("summary") or "")
            it["insight"] = new["insight"]
            it["script"] = new["script"]
            it["body"] = new["body"]
            it["copy_format"] = 2  # 2 = 分段 + [[y/b/r]] 重点高亮
            items_n += 1
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"reformatted {items_n} items in {len(files)} files")


if __name__ == "__main__":
    main()
