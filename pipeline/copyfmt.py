# -*- coding: utf-8 -*-
"""把新闻文案整理成「分段 + 重点高亮」的展示格式。

标记约定（只用于小程序展示，不参与视频配音）：
  [[y:文字]]  金色：关键数字、金额、时间、比例等硬信息
  [[b:文字]]  蓝色：核心动作 / 结论（发布、上线、支持、首个等）
  [[r:文字]]  红色：风险、限制、下降、收费等需要留意的信息
"""
from __future__ import annotations

import re

MARK_RE = re.compile(r"\[\[[byr]:([^\]]+)\]\]")
SENT_RE = re.compile(r"(?<=[。！？!?；;])")

# 金色：日期、金额、比例、规模、性能数字等
GOLD_RE = re.compile(
    r"(?:20\d{2}\s*年(?:\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*[日号])?)?"
    r"|\d{1,2}\s*月\s*\d{1,2}\s*[日号]"
    r"|(?<![A-Za-z0-9.])\d+(?:\.\d+)?\s*(?:%|％|倍|个百分点|个基点|基点|亿元|万元|元|亿美元|亿参数|亿用户|万用户|万台|万辆|万颗|台|辆|家|款|条|项|个|人|小时|分钟|个月|天|周|公里|千米|平方米|平方千米|GB|TB|MB|GHz|MHz|nm|kW|MW|GW|token|TOPS|℃|度)"
    r"|(?<![A-Za-z0-9.])\d+(?:\.\d+)?\s*[万亿]?(?=\s*[台辆家款条项个人])"
    r"|(?i:(?<![A-Za-z0-9.])\d+(?:\.\d+)?\s*(?:b|m|k)(?![A-Za-z])))"
)

BLUE_RE = re.compile(
    r"(?:发布|推出|上线|开源|宣布|支持|新增|接入|合作|落地|收购|融资|获批|实施|生效|启用|升级|提升|降低|增长|下降|领先|首次|首个|首创|突破|完成|达成|签署|调整|延长|免费|补贴|开放|兼容|集成|部署|量产|交付|上市)"
)
RED_RE = re.compile(
    r"(?:风险|警告|限制|禁止|下架|罚款|处罚|裁员|下跌|暴跌|亏损|失败|漏洞|攻击|取消|暂停|终止|退市|违规|召回|缺陷|故障|诉讼|调查)"
)

PUNCT = "，,。；;：:、（）()【】《》〈〉“”\"'‘’！？!?"
LEAD_TRIM = "的了将已正在和与及并也就都是为对向从把被其该本一二三四五六七八九十"
MAX_CLAUSE_HL = 26


def strip_marks(text: str) -> str:
    return MARK_RE.sub(r"\1", str(text or ""))


def _clean_plain(text: str) -> str:
    t = strip_marks(text)
    t = t.replace("\u3000", " ").replace("\xa0", " ").replace("\r", "\n")
    t = re.sub(r"[ \t]+", " ", t)
    # 中文之间的多余空格去掉；保留中英文/数字之间的空格
    t = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", t)
    t = re.sub(r"\s+([，。！？；：、）】》％%])", r"\1", t)
    t = re.sub(r"([，。！？；：、])\s+", r"\1", t)
    t = re.sub(r"([（【《])\s+", r"\1", t)
    t = re.sub(r"^[\s·•▪\-–—]+", "", t)
    return t.strip()


def _sentences(block: str) -> list[str]:
    block = block.strip()
    if not block:
        return []
    parts = [p.strip() for p in SENT_RE.split(block) if p.strip()]
    return parts or [block]


def _paragraphs(text: str, kind: str) -> list[str]:
    clean = _clean_plain(text)
    if not clean:
        return []
    if kind == "insight":
        max_chars, max_sents = 110, 1
    elif kind == "script":
        max_chars, max_sents = 96, 2
    else:
        max_chars, max_sents = 118, 3
    paras: list[str] = []
    for block in re.split(r"\n+", clean):
        sents = _sentences(block)
        cur: list[str] = []
        cur_len = 0
        for s in sents:
            if cur and (cur_len + len(s) > max_chars or len(cur) >= max_sents):
                paras.append("".join(cur))
                cur, cur_len = [], 0
            cur.append(s)
            cur_len += len(s)
        if cur:
            paras.append("".join(cur))
    return paras


def _clause_window(sentence: str, start: int, end: int) -> tuple[int, int]:
    left = start
    while left > 0 and sentence[left - 1] not in PUNCT:
        left -= 1
    right = end
    while right < len(sentence) and sentence[right] not in PUNCT:
        right += 1
    # 整句小句不长时，高亮整个小句，避免从词中间截断
    if right - left <= MAX_CLAUSE_HL:
        s, e = left, right
    else:
        # 长句只高亮动词/关键词及其后紧跟的宾语，前面带上常见修饰词
        s = start
        for mod in ("最高", "最低", "首次", "全面", "正式", "已经", "即将", "计划", "有望", "预计", "将", "已", "可", "能", "不"):
            if sentence[max(left, start - len(mod)):start] == mod:
                s = max(left, start - len(mod))
                break
        e = min(right, end + 12)
        while e < right and sentence[e] in LEAD_TRIM and sentence[e] not in "发布推出上线宣布支持新增接入合作落地收购融资获批实施生效启用升级提升降低增长下降领先首次首个首创突破完成达成签署调整延长免费补贴开放兼容集成部署量产交付上市":
            e -= 1
    while s < e and sentence[s].isspace():
        s += 1
    while e > s and (sentence[e - 1].isspace() or sentence[e - 1] in "的"):
        e -= 1
    return s, e


def _overlaps(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def _highlight_sentence(s: str) -> str:
    n = len(s)
    accepted: list[tuple[int, int, str]] = []

    # 1) 数字/时间/金额优先，全部标金色
    for m in GOLD_RE.finditer(s):
        span = (m.start(), m.end())
        if span[1] - span[0] >= 2 and not any(_overlaps(span, (a, b)) for a, b, _ in accepted):
            accepted.append((span[0], span[1], "y"))

    # 2) 每句最多一处关键动作/风险短语，避免满屏花哨
    red_m = RED_RE.search(s)
    blue_m = BLUE_RE.search(s)
    key_m, key_c = (red_m, "r") if red_m else (blue_m, "b")
    if key_m:
        a, b = _clause_window(s, key_m.start(), key_m.end())
        # 若和金色重叠，尝试裁到不重叠的片段
        if not any(_overlaps((a, b), (x, y)) for x, y, _ in accepted):
            if b - a >= 2:
                accepted.append((a, b, key_c))
        else:
            # 找窗口里最大的无冲突子段
            gold_spans = sorted((x, y) for x, y, c in accepted if c == "y")
            pieces = []
            last = a
            for x, y in gold_spans:
                if y <= a or x >= b:
                    continue
                if x > last:
                    pieces.append((last, min(x, b)))
                last = max(last, y)
            if last < b:
                pieces.append((last, b))
            cleaned = []
            for pa, pb in pieces:
                while pa < pb and s[pa].isspace(): pa += 1
                while pb > pa and s[pb - 1].isspace(): pb -= 1
                if pb - pa >= 2: cleaned.append((pa, pb))
            # 优先保留包含关键词本身的片段，避免把高亮词拆掉后留下半截宾语
            with_kw = [pc for pc in cleaned if pc[0] <= key_m.start() and pc[1] >= key_m.end()]
            piece = None
            if with_kw:
                piece = max(with_kw, key=lambda p: p[1] - p[0])
            elif cleaned:
                # 没有包含关键词的片段就不强行标蓝/红，数字保持金色即可
                piece = None
            if piece and piece[1] - piece[0] >= 2:
                accepted.append((piece[0], piece[1], key_c))

    accepted.sort()
    out, pos = [], 0
    for a, b, c in accepted:
        if a > pos:
            out.append(s[pos:a])
        out.append(f"[[{c}:{s[a:b]}]]")
        pos = b
    if pos < n:
        out.append(s[pos:])
    return "".join(out)


def format_copy(text: str, kind: str = "body") -> str:
    """返回带分段（\n\n）与重点标记的文案。kind: insight / script / body。"""
    paras = _paragraphs(text, kind)
    if not paras:
        return ""
    out_paras = []
    for p in paras:
        out = _highlight_sentence(p)
        # 解读的「发生了什么」如果没命中任何关键词/数字，就把整句事实标重点，保证每条都有视觉抓手
        if kind == "insight" and "[[" not in out and p.startswith("发生了什么："):
            rest = p[len("发生了什么："):].strip()
            if rest:
                out = "发生了什么：[[" + "b:" + rest + "]]"
        out_paras.append(out)
    return "\n\n".join(out_paras)


def plain(text: str) -> str:
    return strip_marks(text)


def _pick_fallback_insight(title: str, body: str) -> str:
    """给缺少解读的旧条目补一句解读：从正文挑最具体的一句，兜底用导语。"""
    clean = _clean_plain(body)
    sents = [s.strip() for s in re.split(r"[。！？；]", clean) if 8 < len(s.strip()) <= 80]
    sents = [s for s in sents if s not in title and not s.startswith(title[:10])]
    if sents:
        def score(x: str) -> int:
            v = 2 if re.search(r"\d", x) else 0
            v += sum(1 for p in (r"(发布|推出|上线|宣布|支持|新增|实现|提升|降低|采用|搭载|印发|实施)", r"(元|万元|%|％|倍|亿|万|条|项)") if re.search(p, x))
            return v
        best = max(sents, key=score)
        return f"简单说，{best}。"
    first = _clean_plain(clean[:100])
    return f"简单说，{first}。" if first else f"这条来自{title[:18]}的最新消息。"


def _pick_fallback_script(title: str, body: str) -> str:
    clean = _clean_plain(body)
    if clean.startswith(title):
        clean = clean[len(title):].lstrip("。，：: ")
    sents = [s.strip() for s in re.split(r"[。！？；]", clean) if len(s.strip()) > 8]
    picked = "。".join(sents[:2])
    if picked:
        return f"{title.rstrip('。')}。{picked}。"
    return f"{title.rstrip('。')}。"


def rewrite_item_copy(title: str, insight: str = "", script: str = "", body: str = "") -> dict:
    """补齐缺失的旧文案并统一格式化（分段 + 高亮）。"""
    plain_body = _clean_plain(body)
    plain_script = _clean_plain(script)
    plain_insight = _clean_plain(insight)
    if len(plain_insight) < 12:
        plain_insight = _pick_fallback_insight(title or "", plain_body)
    if len(plain_script) < 20:
        plain_script = _pick_fallback_script(title or "", plain_body)
    return {
        "insight": format_copy(plain_insight, "insight"),
        "script": format_copy(plain_script, "script"),
        "body": format_copy(plain_body, "body"),
    }
