# -*- coding: utf-8 -*-
"""主流程：时间窗与条数计算 → 采集 → 去重打分 → 本地模型精排 → 落盘 → 口播视频。"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone

import collectors
import copyfmt
import insight as insight_maker
import ranker
import video_maker

BASE = os.path.dirname(os.path.abspath(__file__))
TZ = timezone(timedelta(hours=8))


def load_json(path, default=None):
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    return default if default is not None else {}


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


class Logger:
    def __init__(self, log_dir: str, tag: str):
        os.makedirs(log_dir, exist_ok=True)
        self.path = os.path.join(log_dir, f"{tag}.log")
        self.f = open(self.path, "a", encoding="utf-8")

    def __call__(self, msg=""):
        line = f"[{datetime.now(TZ).strftime('%H:%M:%S')}] {msg}"
        print(line, flush=True)
        self.f.write(line + "\n")
        self.f.flush()

    def close(self):
        self.f.close()


def fmt_dur(hours: float) -> str:
    if hours < 1:
        return f"{int(hours*60)}分钟"
    if abs(hours - round(hours)) < 0.05:
        return f"{int(round(hours))}小时"
    return f"{hours:.1f}小时"


def compute_window(cfg, state, now: datetime, force_hours: float = 0):
    items_cfg = cfg["items"]
    if force_hours > 0:
        start = now - timedelta(hours=force_hours)
        gap_h = force_hours
        n = max(items_cfg["min"], min(items_cfg["max"], int(math.floor(gap_h / items_cfg["hours_per_item"]))))
        return start, now, gap_h, n
    last = state.get("last_success_time")
    if last:
        try:
            start = datetime.fromisoformat(last)
            if start.tzinfo is None:
                start = start.replace(tzinfo=TZ)
        except Exception:
            start = now - timedelta(hours=items_cfg["first_run_hours"])
    else:
        start = now - timedelta(hours=items_cfg["first_run_hours"])
    max_h = items_cfg["window_max_hours"]
    gap_h = (now - start).total_seconds() / 3600
    if gap_h > max_h:
        start = now - timedelta(hours=max_h)
        gap_h = max_h
    if gap_h < 0.5:
        gap_h = 0.5
        start = now - timedelta(minutes=30)
    n = int(math.floor(gap_h / items_cfg["hours_per_item"]))
    n = max(items_cfg["min"], min(items_cfg["max"], n))
    return start, now, gap_h, n


def within_window(items, start: datetime, end: datetime):
    s_ts, e_ts = int(start.timestamp()), int(end.timestamp())
    return [it for it in items if s_ts - 120 <= it["ts"] <= e_ts + 60]


def render_brief(day, industry, label, window, items, meta):
    lines = [
        f"# {label} · 每日简报 {day}",
        "",
        f"- 时间窗：{window['start'][:16].replace('T', ' ')} → {window['end'][:16].replace('T', ' ')}（{fmt_dur(window['hours'])}）",
        f"- 本期条数：{len(items)}（按间隔/2 计算，封顶 12）",
        f"- 筛选：规则初筛 + {'本地模型 ' + meta['model'] if meta.get('model') else '模板降级'}",
        "",
    ]
    if items and items[0].get("out_of_window"):
        lines.insert(3, "- 说明：该行业在时间窗内无新发布，以下为最近一批内容（窗口外）\n")
    for i, it in enumerate(items, 1):
        lines += [
            f"## {i}. {it['title']}",
            "",
            f"{it['source']} · {it['published_at'][5:16].replace('T', ' ')}"
            + (f" · 重要度 {it.get('final_score', 0):.0f}" if it.get("final_score") else ""),
            "",
            it.get("summary") or it.get("summary_script") or "",
            "",
            f"**解读**：{it.get('insight') or ''}",
            "",
            f"原文：{it['url']}",
            "",
        ]
    return "\n".join(lines)


def render_script(day, label, window, items, n_target):
    cps = 4.4
    total_chars = 0
    lines = [f"# {label} 口播稿 · {day}", ""]
    intro = (f"今天是{day}，这里是{label}速览。"
             f"从{fmt_dur(window['hours'])}前到现在，一共筛出{len(items)}条值得关注的进展。")
    lines += [f"【片头】{intro}", ""]
    total_chars += len(intro)
    for i, it in enumerate(items, 1):
        s = it.get("summary_script") or it.get("summary") or it["title"]
        total_chars += len(s) + len(it["title"])
        lines += [f"【第{i}条】{it['title']}", s, ""]
    lines += [
        "【片尾】以上内容均来自公开报道，仅供信息参考。",
        "",
        f"> 预估时长：{total_chars / cps / 60:.1f} 分钟（{total_chars} 字 / {cps} 字每秒）",
    ]
    return "\n".join(lines)


def cleanup_old(output_root: str, retention_days: int, log):
    if retention_days <= 0:
        return
    cutoff = datetime.now(TZ).date() - timedelta(days=retention_days)
    try:
        for name in os.listdir(output_root):
            path = os.path.join(output_root, name)
            if not os.path.isdir(path) or not name.startswith("20"):
                continue
            try:
                d = datetime.strptime(name, "%Y-%m-%d").date()
            except ValueError:
                continue
            if d < cutoff:
                shutil.rmtree(path, ignore_errors=True)
                log(f"  清理旧日期目录 {name}")
    except FileNotFoundError:
        pass


def merge_existing(ind_dir: str, items: list[dict], cap: int) -> list[dict]:
    """同一天多次运行（多次开机）时，把新批次并入当天已有的新闻，按重要度保留前 cap 条。"""
    data = load_json(os.path.join(ind_dir, "news.json"), {})
    old = []
    for it in data.get("items", []):
        old.append({
            "id": it.get("id"), "title": it.get("title", ""), "url": it.get("url", ""),
            "source": it.get("source", ""), "published_at": it.get("published_at", ""),
            "summary": it.get("summary", ""), "summary_script": it.get("script", ""),
            "insight": it.get("insight", ""),
            "reason": it.get("reason", ""), "is_trend": it.get("is_trend", False),
            "cluster_count": it.get("cluster_count", 1), "rule_score": it.get("rule_score") or 0,
            "final_score": it.get("final_score"), "body": it.get("body", ""),
            "out_of_window": it.get("out_of_window", False),
        })
    seen_ids = {it["id"] for it in items}
    seen_titles = {ranker.norm_title(it["title"])[:24] for it in items}
    for it in old:
        if it["id"] in seen_ids or ranker.norm_title(it["title"])[:24] in seen_titles:
            continue
        items.append(it)

    def score(x):
        fs = x.get("final_score")
        return fs if fs is not None else (x.get("rule_score") or 0) * 10

    items.sort(key=lambda x: -score(x))
    return items[:cap]


def exclude_seen(out_root: str, day: str, industry: str, items: list[dict], days: int) -> list[dict]:
    """跨天去重：前几天已经播过的同一条，今天不再重复（政策类更新慢，容易连着几天一样）。"""
    try:
        d = datetime.strptime(day, "%Y-%m-%d").date()
    except ValueError:
        return items
    seen = set()
    for name in os.listdir(out_root):
        try:
            nd = datetime.strptime(name, "%Y-%m-%d").date()
        except ValueError:
            continue
        if nd == d or not (0 <= (d - nd).days <= days):
            continue
        p = os.path.join(out_root, name, industry, "news.json")
        if os.path.exists(p):
            for it in load_json(p, {}).get("items", []):
                seen.add(ranker.norm_title(it.get("title", ""))[:24])
    if not seen:
        return items
    kept = [it for it in items if ranker.norm_title(it["title"])[:24] not in seen]
    return kept


def run_industry(industry, ind_cfg, cfg, window, n_target, log, want_video):
    start, end, gap_h = window
    min_h = float(ind_cfg.get("window_min_hours") or 0)
    if min_h and gap_h < min_h:
        start, gap_h = end - timedelta(hours=min_h), min_h
        log(f"  该行业更新较慢，按 {fmt_dur(gap_h)} 窗口取内容")
    log(f"\n===== {ind_cfg['label']} | 目标 {n_target} 条 | 间隔 {fmt_dur(gap_h)} =====")
    raw, errors = collectors.collect_industry(industry, ind_cfg, cfg, log)
    log(f"  原始 {len(raw)} 条，失败 {len(errors)} 源")
    kept = within_window(raw, start, end)
    log(f"  窗口内 {len(kept)} 条")
    out_of_window = False
    if not kept:
        out_of_window = True
        kept = sorted(raw, key=lambda x: -x["ts"])[: n_target * 2]
        log(f"  窗口内无新内容，回退取最近 {len(kept)} 条（标记为窗口外）")

    items = ranker.dedupe(kept)
    items = ranker.apply_rule_scores(items, ind_cfg["keywords"], int(end.timestamp()))
    for it in items:
        it["out_of_window"] = out_of_window
    items = ranker.drop_noise(items, ind_cfg.get("drop_title_pattern"))
    log(f"  去重后 {len(items)} 条可入选（已滤掉广告/行情快讯/跑题）")

    # 例行数据/短行情不进精排候选，避免 5 分钟简报被 PMI、税收这类条目占掉
    llm_pool = [it for it in items if it.get("_routine", 0) == 0] or items
    cand_n = max(n_target, min(len(llm_pool), n_target * 2, cfg["llm"]["max_candidates"]))
    llm_items, model = ranker.ollama_rank(llm_pool[:cand_n], ind_cfg["label"], n_target, cfg, log)

    if llm_items:
        pool = list(llm_items)
        used = {it["id"] for it in pool}
        # 3B 模型判断不稳，用「模型分 + 规则分」各半，避免它把例行数据顶到前面
        for it in pool:
            it["final_score"] = round(0.5 * it["final_score"] + 0.5 * min(100.0, it["rule_score"] * 10), 1)
        for it in items:
            if it["id"] in used:
                continue
            it["final_score"] = it["rule_score"] * 10
            it["reason"] = "规则补位"
            it["summary_script"] = ""
            pool.append(it)
        pool.sort(key=lambda x: -x["final_score"])
    else:
        for it in items:
            it["final_score"] = it["rule_score"] * 10
            it["reason"] = "规则排序"
            it["summary_script"] = ""
        pool = list(items)

    max_per = 1 if len(pool) >= n_target * 1.4 else 2
    final = ranker.diversify(pool, n_target, max_per_topic=max_per)
    # 每条补一段白话解读，并直接拿它当口播稿（通俗、长度可控，视频与简报共用）
    ranker.ensure_insight(final, log, cfg)
    cps = (cfg["video"].get("cps_by_industry") or {}).get(industry,
                                                           cfg["video"].get("chars_per_second", 4.4))
    budget = int(cfg["video"].get("target_seconds", 300) * cps)
    ranker.build_scripts(final, n_target, budget)
    # 对外展示的「这条到底在说什么」统一成「发生了什么 + 跟我有什么关系」两段
    for it in final:
        it["insight"] = insight_maker.make_insight(
            it.get("title", ""), it.get("body") or it.get("summary") or "",
            industry, it.get("source", ""))
    return final, errors, model, gap_h


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--industry", default="", help="只跑某个行业")
    ap.add_argument("--no-video", action="store_true")
    ap.add_argument("--date", default="", help="输出日期目录，默认今天")
    ap.add_argument("--force", action="store_true", help="忽略锁文件")
    ap.add_argument("--no-merge", action="store_true", help="不合并当天已有内容")
    ap.add_argument("--hours", type=float, default=0, help="强制指定时间窗小时数（调试用）")
    args = ap.parse_args()

    cfg = load_json(os.path.join(BASE, "config.json"))
    sources = load_json(os.path.join(BASE, "sources.json"))
    state_path = os.path.join(BASE, cfg.get("state_file", "state.json"))
    state = load_json(state_path, {"runs": []})

    now = datetime.now(TZ)
    tag = now.strftime("%Y-%m-%d_%H%M%S")
    log = Logger(os.path.join(BASE, cfg["log_dir"]), tag)
    t_start = time.time()

    # 一天只跑一次：当天已成功采集过就直接退出。
    # --force / --hours / --industry 视为手动调试，跳过该判断。
    day = args.date or now.strftime("%Y-%m-%d")
    day_dir = os.path.join(cfg["output_root"], day)
    done_flag = os.path.join(day_dir, ".collected.json")
    manual_run = args.force or args.hours > 0 or bool(args.industry)
    if not manual_run and os.path.exists(done_flag):
        info = load_json(done_flag, {})
        log(f"今天（{day}）已经采集过：{str(info.get('finished_at', '未知'))[:16]} 完成，"
            f"共 {info.get('total', 0)} 条，本次跳过。")
        log("如需强制重跑：python pipeline.py --force")
        log.close()
        return 0

    lock = os.path.join(BASE, "pipeline.lock")
    if os.path.exists(lock) and not args.force:
        age = time.time() - os.path.getmtime(lock)
        if age < 7200:
            log(f"已有运行中的任务（{int(age)}s 前启动），退出。")
            return 0
        log("残留锁超过 2 小时，继续执行。")
    with open(lock, "w") as f:
        f.write(tag)

    try:
        start, end, gap_h, n_target = compute_window(cfg, state, now, args.hours)
        log(f"运行开始 {now.strftime('%Y-%m-%d %H:%M:%S')}")
        log(f"时间窗 {start.strftime('%m-%d %H:%M')} → {end.strftime('%m-%d %H:%M')} "
            f"（{fmt_dur(gap_h)}），每行业 {n_target} 条")

        # 模型探测
        model = ranker.pick_model(cfg["llm"]["base_url"], cfg["llm"]["model"],
                                  cfg["llm"].get("fallback_models", []))
        if model:
            cfg["llm"]["_active_model"] = model
            log(f"本地模型可用：{model}")
        else:
            log("本地模型不可用（Ollama 未启动或无模型），本次走规则排序 + 模板口播稿")

        out_root = cfg["output_root"]
        industries = [args.industry] if args.industry else cfg["industries"]

        results = {}
        for industry in industries:
            ind_cfg = sources[industry]
            try:
                items, errors, used_model, used_hours = run_industry(
                    industry, ind_cfg, cfg, (start, end, gap_h), n_target, log, not args.no_video)
            except Exception as e:
                log(f"  [行业失败] {industry}: {e}")
                log(traceback.format_exc()[-600:])
                continue
            if not items:
                log(f"  {industry} 无可用新闻，跳过落盘")
                continue

            ind_dir = os.path.join(day_dir, industry)
            ind_cfg = sources[industry]
            os.makedirs(ind_dir, exist_ok=True)
            dd = int(ind_cfg.get("dedupe_days") or 0)
            if dd and not args.no_merge:
                before = len(items)
                fresh = exclude_seen(out_root, day, industry, items, dd)
                if len(fresh) >= 2:
                    items = fresh
                    log(f"  去掉前几天已播过的 {before - len(items)} 条")
                elif before:
                    log(f"  近 {dd} 天没有新内容，保留最新 {len(items)} 条（可能与前几日重复）")
            if not args.no_merge:
                before = len(items)
                items = merge_existing(ind_dir, items, cfg["items"]["max"])
                if len(items) != before:
                    log(f"  合并当天已有新闻 → {len(items)} 条")
            window_meta = {"start": (end - timedelta(hours=used_hours)).isoformat(),
                           "end": end.isoformat(),
                           "hours": round(used_hours, 2)}
            payload = {
                "date": day, "industry": industry, "label": ind_cfg["label"],
                "generated_at": now.isoformat(), "window": window_meta,
                "target_count": n_target, "count": len(items),
                "model": used_model, "degraded": used_model is None,
                "out_of_window": any(it.get("out_of_window") for it in items),
                "source_errors": errors,
                "items": [{
                    "rank": i + 1, "id": it["id"], "title": it["title"], "url": it["url"],
                    "source": it["source"], "published_at": it["published_at"],
                    "out_of_window": bool(it.get("out_of_window")),
                    "summary": it.get("summary") or "",
                    "script": copyfmt.format_copy(it.get("summary_script") or "", "script"),
                    "insight": copyfmt.format_copy(it.get("insight") or "", "insight"),
                    "reason": it.get("reason") or "", "is_trend": bool(it.get("is_trend")),
                    "cluster_count": it.get("cluster_count", 1),
                    "rule_score": it.get("rule_score"),
                    "final_score": it.get("final_score"),
                    "body": copyfmt.format_copy((it.get("body") or "")[:800], "body"),
                    "copy_format": 2,
                } for i, it in enumerate(items)],
            }
            save_json(os.path.join(ind_dir, "news.json"), payload)
            with open(os.path.join(ind_dir, "简报.md"), "w", encoding="utf-8") as f:
                f.write(render_brief(day, industry, ind_cfg["label"], window_meta, items,
                                     {"model": used_model}))
            with open(os.path.join(ind_dir, "口播稿.md"), "w", encoding="utf-8") as f:
                f.write(render_script(day, ind_cfg["label"], window_meta, items, n_target))

            video_info = None
            if cfg["video"]["enabled"] and not args.no_video:
                try:
                    ctx = {
                        "color": ind_cfg["color"], "label": ind_cfg["label"],
                        "date_text": now.strftime("%Y年%m月%d日"),
                        "window_text": f"{fmt_dur(used_hours)}前到现在",
                        "industry": industry,
                    }
                    video_info = video_maker.make_industry_video(
                        ctx, items, os.path.join(ind_dir, "口播视频.mp4"), cfg, log)
                except Exception as e:
                    log(f"  [视频失败] {industry}: {type(e).__name__} {e}")

            results[industry] = {"count": len(items), "model": used_model,
                                 "video": video_info, "errors": errors}
            log(f"  → {ind_dir} 已写入 {len(items)} 条")

        # 当日汇总
        if results:
            with open(os.path.join(day_dir, "当日汇总.md"), "w", encoding="utf-8") as f:
                f.write(f"# {day} 每日行业简报\n\n")
                f.write(f"生成时间：{now.strftime('%Y-%m-%d %H:%M')}　"
                        f"时间窗：{fmt_dur(gap_h)}\n\n")
                for ind in industries:
                    data = load_json(os.path.join(day_dir, ind, "news.json"), {})
                    if not data:
                        continue
                    f.write(f"## {data.get('label', ind)}（{data.get('count', 0)} 条）\n\n")
                    for it in data.get("items", []):
                        f.write(f"- **{it['title']}** — {it['source']} {it['published_at'][5:16].replace('T',' ')}\n")
                        if it.get("insight"):
                            f.write(f"  - 解读：{it['insight']}\n")
                    if os.path.exists(os.path.join(day_dir, ind, "口播视频.mp4")):
                        f.write(f"\n口播视频：{ind}/口播视频.mp4\n\n")

        # 状态
        run = {
            "started_at": now.isoformat(), "elapsed_s": round(time.time() - t_start, 1),
            "window_hours": round(gap_h, 2), "target": n_target,
            "model": cfg["llm"].get("_active_model"), "results": results,
        }
        state.setdefault("runs", []).insert(0, run)
        state["runs"] = state["runs"][:30]
        state["last_boot_time"] = state.get("last_boot_time")
        if results:
            state["last_success_time"] = end.isoformat()
        state["last_run_at"] = now.isoformat()
        save_json(state_path, state)

        # 打上"今天已完成"标记：同一自然日再开机不会重复采集
        if results and not args.industry:
            total = sum(r["count"] for r in results.values())
            save_json(done_flag, {
                "date": day,
                "finished_at": now.isoformat(),
                "elapsed_s": round(time.time() - t_start, 1),
                "total": total,
                "industries": {k: v["count"] for k, v in results.items()},
            })
            log(f"已记录 {day} 采集完成（共 {total} 条），今天再次开机将自动跳过。")

        cleanup_old(out_root, cfg.get("retention_days", 14), log)

        log(f"完成，用时 {(time.time()-t_start)/60:.1f} 分钟。产物目录：{day_dir}")
        return 0
    finally:
        try:
            os.remove(lock)
        except Exception:
            pass
        log.close()


if __name__ == "__main__":
    sys.exit(main())
