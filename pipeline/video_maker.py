# -*- coding: utf-8 -*-
"""口播视频合成：edge-tts 配音 + PIL 图文卡片 + SRT 字幕 + ffmpeg 合成。"""
from __future__ import annotations

import asyncio
import difflib
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime

import edge_tts
import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
BG = (14, 17, 22)
FG = (238, 241, 246)
SUB = (154, 164, 178)
CHIP_BG = (32, 38, 48)


def _font(path: str, size: int):
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.truetype("C:\\Windows\\Fonts\\msyh.ttc", size)


NO_HEAD = set("%％。，、；：！？）》」”’·)|")


def _norm_text(s: str) -> str:
    return re.sub(r"[\s\W_]+", "", s or "")


def _echo(sentence: str, title: str, th: float = 0.55) -> bool:
    """判断这句是否只是把标题/文号又念了一遍（政策类公文常见）。"""
    ns, nt = _norm_text(sentence), _norm_text(title)
    if not ns or not nt:
        return False
    if ns.startswith(nt[:14]) or (nt[:14] and nt[:14] in ns):
        return True
    return difflib.SequenceMatcher(None, ns[:60], nt[:60]).ratio() >= th


def wrap(draw, text, font, max_w):
    lines, cur = [], ""
    for ch in text:
        if ch == "\n":
            lines.append(cur)
            cur = ""
            continue
        if draw.textlength(cur + ch, font=font) > max_w and cur:
            if ch in NO_HEAD:
                # 百分号/标点不单独落到行首，宁可让本行略微超出
                lines.append(cur + ch)
                cur = ""
            else:
                lines.append(cur)
                cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines


def draw_chip(d, xy, text, font, color, pad=(14, 7)):
    x, y = xy
    w = d.textlength(text, font=font)
    h = font.size + pad[1] * 2
    d.rounded_rectangle([x, y, x + w + pad[0] * 2, y + h], radius=h // 2, fill=CHIP_BG)
    d.text((x + pad[0], y + pad[1] - 2), text, font=font, fill=color)
    return h


def render_card(path, kind, ctx, cfg):
    W, H = cfg["video"]["width"], cfg["video"]["height"]
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    accent = ctx["color"]
    # 背景装饰
    d.rectangle([0, 0, W, 6], fill=accent)
    for i in range(0, W, 4):
        alpha = int(10 * (i / W))
        d.line([(i, H - 120), (i, H)], fill=(BG[0] + alpha, BG[1] + alpha, BG[2] + alpha))

    f_small = _font(cfg["video"]["font_path"], 24)
    f_mid = _font(cfg["video"]["font_path"], 30)
    f_title = _font(cfg["video"]["font_bold"], 46)
    f_big = _font(cfg["video"]["font_bold"], 56)
    f_num = _font(cfg["video"]["font_bold"], 110)

    # 顶部信息条
    draw_chip(d, (84, 62), ctx["label"], f_small, accent)
    d.text((84 + d.textlength(ctx["label"], font=f_small) + 40, 68),
           ctx["date_text"], font=f_small, fill=SUB)

    if kind == "intro":
        d.text((84, 210), ctx["headline"], font=f_big, fill=FG)
        lines = wrap(d, ctx["sub"], f_mid, W - 168)
        y = 300
        for ln in lines[:3]:
            d.text((84, y), ln, font=f_mid, fill=SUB)
            y += 44
        draw_chip(d, (84, H - 150), ctx["meta"], f_small, (200, 210, 225))
    elif kind == "item":
        d.text((78, 150), ctx["index"], font=f_num, fill=accent)
        title_lines = wrap(d, ctx["title"], f_title, W - 300)
        y = 168
        for ln in title_lines[:3]:
            d.text((260, y), ln, font=f_title, fill=FG)
            y += 58
        d.text((260, y + 6), ctx["meta"], font=f_small, fill=SUB)
        y += 56
        bullets = ctx["bullets"][:3]
        for b in bullets:
            d.ellipse([262, y + 12, 272, y + 22], fill=accent)
            lines = wrap(d, b, f_mid, W - 380)
            if len(lines) > 2:
                lines = lines[:2]
                lines[1] = lines[1][:-1] + "…"
            for ln in lines:
                d.text((290, y), ln, font=f_mid, fill=(206, 214, 226))
                y += 42
            y += 16
    else:  # outro
        d.text((84, 170), "趋势小结", font=f_big, fill=FG)
        y = 270
        for b in ctx["bullets"][:4]:
            d.ellipse([88, y + 10, 100, y + 22], fill=accent)
            for ln in wrap(d, b, f_mid, W - 220)[:2]:
                d.text((120, y), ln, font=f_mid, fill=(206, 214, 226))
                y += 44
            y += 14
        d.text((84, H - 92), ctx["footer"], font=f_small, fill=(120, 130, 146))

    img.save(path)
    return path


def audio_duration(path: str) -> float:
    out = subprocess.run([FFMPEG, "-hide_banner", "-i", path],
                         capture_output=True, text=True, encoding="utf-8", errors="ignore").stderr
    m = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", out)
    if not m:
        return 0.0
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


def tts_segment(text: str, out_mp3: str, cfg) -> list[dict]:
    """合成一段语音，返回句级时间轴（相对本段起点，秒）。"""
    v = cfg["video"]

    async def run():
        c = edge_tts.Communicate(text, v["voice"], rate=v["rate"], boundary="SentenceBoundary")
        marks = []
        with open(out_mp3, "wb") as f:
            async for ch in c.stream():
                if ch["type"] == "audio":
                    f.write(ch["data"])
                elif ch["type"] == "SentenceBoundary":
                    marks.append({
                        "t": ch["offset"] / 1e7,
                        "d": ch["duration"] / 1e7,
                        "text": ch.get("text", ""),
                    })
        return marks

    return asyncio.run(run())


def tts_segment_retry(text: str, out_mp3: str, cfg, tries: int = 3) -> list[dict]:
    """edge-tts 偶发超时/断连，重试几次再放弃。"""
    last = None
    for i in range(tries):
        try:
            marks = tts_segment(text, out_mp3, cfg)
            if os.path.getsize(out_mp3) > 1024:
                return marks
            raise RuntimeError("音频过短")
        except Exception as e:  # noqa: BLE001
            last = e
            print(f"      [TTS] 第 {i+1} 次失败 {type(e).__name__}，重试", flush=True)
            time.sleep(3 + i * 3)
    raise last


def split_subtitle(text: str, max_len: int = 20) -> list[str]:
    parts = [p.strip() for p in re.split(r"(?<=[，。；！？])", text) if p.strip()]
    lines = []
    for p in parts:
        while len(p) > max_len:
            lines.append(p[:max_len])
            p = p[max_len:]
        if p:
            lines.append(p)
    return lines


def srt_time(t: float) -> str:
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = t % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}".replace(".", ",")


def build_srt(lines, path):
    with open(path, "w", encoding="utf-8") as f:
        for i, (start, end, text) in enumerate(lines, 1):
            f.write(f"{i}\n{srt_time(start)} --> {srt_time(end)}\n{text}\n\n")


def compose(images, durations, voice_mp3, srt, out_mp4, cfg, workdir):
    v = cfg["video"]
    img_list = os.path.join(workdir, "images.txt")
    with open(img_list, "w", encoding="utf-8") as f:
        for img, dur in zip(images, durations):
            f.write(f"file '{img}'\nduration {dur:.2f}\n")
        f.write(f"file '{images[-1]}'\n")
    srt_name = os.path.basename(srt)
    style = ("FontName=Microsoft YaHei,FontSize=18,PrimaryColour=&H00FFFFFF,"
             "OutlineColour=&H90000000,BorderStyle=1,Outline=2,Shadow=0,"
             "Alignment=2,MarginV=42")
    cmd = [
        FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "concat", "-safe", "0", "-i", img_list,
        "-i", voice_mp3,
        "-vf", f"subtitles={srt_name}:force_style='{style}'",
        "-c:v", "libx264", "-preset", v.get("preset", "veryfast"), "-crf", str(v.get("crf", 23)),
        "-pix_fmt", "yuv420p", "-r", str(v.get("fps", 25)),
        "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart",
        out_mp4,
    ]
    p = subprocess.run(cmd, cwd=workdir, capture_output=True, text=True,
                       encoding="utf-8", errors="ignore")
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg 失败: {p.stderr[:400]}")
    return out_mp4


def make_industry_video(ctx, items, out_mp4, cfg, log=print):
    """ctx: dict(kind, color, label, date_text, window_text, industry)"""
    v = cfg["video"]
    target = v.get("target_seconds", 300)
    cps = (v.get("cps_by_industry") or {}).get(ctx.get("industry", ""), v.get("chars_per_second", 4.4))
    n = len(items)
    intro_chars = 62
    outro_chars = 150
    per_item = max(56, int((target - 20 - 26) * cps - intro_chars - outro_chars) // max(1, n))

    segs = []
    segs.append({
        "kind": "intro",
        "text": f"今天是{ctx['date_text']}，这里是{ctx['label']}速览。"
                f"从{ctx['window_text']}，一共筛出{n}条值得关注的进展。",
        "headline": f"{ctx['label']}速览",
        "sub": f"本期 {n} 条 · 覆盖 {ctx['window_text']}",
        "meta": "豆包 · 每日行业简报",
    })
    for i, it in enumerate(items, 1):
        script = it.get("summary_script") or it.get("summary") or it["title"]
        if len(script) > per_item * 1.35:
            cut = int(per_item * 1.35)
            head = script[:cut]
            # 优先在句末截断，实在没有句号就用省略号收尾
            idx = max(head.rfind("。"), head.rfind("；"), head.rfind("！"), head.rfind("？"))
            script = head[: idx + 1] if idx > cut * 0.55 else head.rstrip("，、；：") + "…"
        sents = [s.strip() for s in re.split(r"[。！？]", script) if len(s.strip()) > 8]
        bullets = [s for s in sents if not _echo(s, it["title"])][:3]
        if not bullets:
            # 政策公文正文常整句复述标题，退到原文里找不属于标题的句子
            body_sents = [s.strip() for s in re.split(r"[。！？；]", it.get("body") or "") if len(s.strip()) > 10]
            bullets = [s for s in body_sents if not _echo(s, it["title"])][:3]
        if not bullets:
            # 公文类标题已把信息说全，正文全是复述时不硬塞要点，卡片只留标题
            bullets = []
        segs.append({
            "kind": "item",
            "text": f"第{i}条，{it['title']}。{script}",
            "index": f"{i:02d}",
            "title": it["title"],
            "meta": f"{it['source']} · {it['published_at'][5:16].replace('T', ' ')}",
            "bullets": bullets,
        })
    trends = [it for it in items if it.get("is_trend")][:3]
    bullets = [f"{it['title'].rstrip('。')}——{it.get('reason') or '值得持续跟踪'}" for it in trends]
    if not bullets:
        bullets = [f"{it['title'].rstrip('。')}" for it in items[:3]]
    segs.append({
        "kind": "outro",
        "text": "最后做个趋势小结。" + "；".join(b.rstrip("。") for b in bullets) + "。以上内容均来自公开报道，仅供信息参考。",
        "bullets": bullets,
        "footer": "内容来自公开新闻源，仅供内部参考 · 豆包",
    })

    workdir = tempfile.mkdtemp(prefix="newsvid_")
    images, durations, audios, subtitle_lines = [], [], [], []
    cursor = 0.0
    for idx, seg in enumerate(segs):
        mp3 = os.path.join(workdir, f"seg{idx:02d}.mp3")
        marks = tts_segment_retry(seg["text"], mp3, cfg)
        dur = audio_duration(mp3) or (len(seg["text"]) / cps)
        img = os.path.join(workdir, f"card{idx:02d}.png")
        render_card(img, seg["kind"], {**ctx, **seg}, cfg)
        images.append(img)
        audios.append(mp3)
        durations.append(round(dur, 2))

        # 字幕：按句时间轴切分
        lines = split_subtitle(seg["text"], 20 if seg["kind"] == "item" else 22)
        if marks:
            for m in marks:
                sub_lines = split_subtitle(m["text"], 20)
                total = max(1, sum(len(s) for s in sub_lines))
                t0 = cursor + m["t"]
                for s in sub_lines:
                    d_ = m["d"] * len(s) / total
                    subtitle_lines.append((t0, t0 + max(0.9, d_), s))
                    t0 += d_
        else:
            total = max(1, sum(len(s) for s in lines))
            t0 = cursor
            for s in lines:
                d_ = dur * len(s) / total
                subtitle_lines.append((t0, t0 + max(0.9, d_), s))
                t0 += d_
        cursor += dur

    # 音频拼接
    voice = os.path.join(workdir, "voice.mp3")
    alist = os.path.join(workdir, "audio.txt")
    with open(alist, "w", encoding="utf-8") as f:
        for a in audios:
            f.write(f"file '{a}'\n")
    p = subprocess.run([FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "concat", "-safe", "0", "-i", alist,
                        "-c:a", "libmp3lame", "-q:a", "4", voice],
                       capture_output=True, text=True, encoding="utf-8", errors="ignore")
    if p.returncode != 0:
        raise RuntimeError(f"音频拼接失败: {p.stderr[:300]}")

    srt = os.path.join(workdir, "sub.srt")
    build_srt(subtitle_lines, srt)
    compose(images, durations, voice, srt, out_mp4, cfg, workdir)
    total = sum(durations)
    log(f"    视频 {os.path.basename(out_mp4)} 时长 {int(total//60)}:{int(total%60):02d} "
        f"卡片 {len(images)} 条 {n} 每条稿 {per_item} 字")
    return {"seconds": round(total, 1), "cards": len(images), "per_item_chars": per_item}
