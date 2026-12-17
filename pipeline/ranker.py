# -*- coding: utf-8 -*-
"""去重、规则打分、本地大模型精排、口播稿生成（含降级模板）。"""
from __future__ import annotations

import difflib
import json
import re
import time
from datetime import datetime

import requests

TZ_OFFSET = 8

BAD_WORDS = ["广告", "推广", "优惠券", "星座", "比分", "赛程", "抽奖", "直播回放",
             "点击查看", "扫码", "加微信", "免责声明", "版权声明", "活动报名",
             "Black Friday", "Prime Day", "折扣", "促销", "Deal"]

# 行情快照 / 例行数据发布：信息量低，不能进「重量级」栏
ROUTINE_PATTERNS = [
    r"(?i)shibor", r"逆回购", r"中标利率", r"(净回笼|净投放)", r"同业存单",
    r"(地方债|专项债).{0,14}(发行|中标|利率)", r"(收益率).{0,8}\d\.\d",
    r"(涨停|跌停|涨超|跌超|跌幅|涨幅|大涨|大跌).{0,6}\d", r"(报收|收于|报)\s*\d+\.\d",
    r"(两市|沪深).{0,12}(成交|上涨|下跌|震荡)", r"(开盘|收盘|早盘|午盘|尾盘|低开|高开|收涨|收跌)",
    r"(概念|板块).{0,6}(走强|拉升|异动|活跃|涨幅居前)", r"(融资余额|北向资金|南向资金)",
    r"(同比|环比)[^，。；]{0,8}[-+]?\d+(\.\d+)?[%％]", r"(预期|前值)\s*[-+]?\d",
    r"(?i)\bPMI\b\s*[\d.]+", r"(今日|本周).{0,8}(关注|数据|前瞻)$",
]
ROUTINE_RE = [re.compile(p) for p in ROUTINE_PATTERNS]
AD_RE = re.compile(r"(?i)(black friday|prime day|deal|优惠|折扣|促销|点击购买|限时|开户|荐股|布局良机|低费率|吸金|配置窗口|投资良机|日内请重点关注|今日重点关注|财经日历)")
TUTORIAL_RE = re.compile(r"(必看|手把手|教你|怎样|如何|入门|科普|攻略|盘点|一览|小白|解读｜|\?)")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def norm_title(t: str) -> str:
    return re.sub(r"[\s\W_]+", "", (t or "").lower())


def dedupe(items: list[dict]) -> list[dict]:
    """标题近似的视为同一事件，保留信息量更大的一条，cluster_count 累加。"""
    items = sorted(items, key=lambda x: (-x["ts"], -len(x.get("body") or "")))
    kept: list[dict] = []
    for it in items:
        key = norm_title(it["title"])[:24]
        hit = None
        for k in kept:
            if difflib.SequenceMatcher(None, key, norm_title(k["title"])[:24]).ratio() >= 0.82:
                hit = k
                break
        if hit:
            hit["cluster_count"] = hit.get("cluster_count", 1) + 1
            if len(it.get("body") or "") > len(hit.get("body") or ""):
                hit["body"] = it["body"]
                hit["summary"] = it["summary"]
            continue
        it["cluster_count"] = 1
        kept.append(it)
    return kept


def keyword_hits(text: str, keywords: list[str]) -> float:
    text = text or ""
    hits = sum(1 for k in keywords if k and k.lower() in text.lower())
    return min(4.0, hits * 0.75)


def rule_score(it: dict, keywords: list[str], now_ts: int) -> float:
    age_h = max(0.0, (now_ts - it["ts"]) / 3600)
    fresh = max(0.0, 1 - age_h / 48) * 2.2
    kw = keyword_hits(it["title"] + " " + (it.get("summary") or ""), keywords)
    cluster = min(4.5, (it.get("cluster_count", 1) - 1) * 1.5)
    w = it.get("source_weight", 2) * 0.9
    body = 1.2 if len(it.get("body") or "") > 450 else (0.6 if len(it.get("body") or "") > 280 else 0.0)
    pen = sum(1.2 for b in BAD_WORDS if b in (it["title"] + (it.get("summary") or "")))
    routine = it.get("_routine", 0)
    if routine:
        pen += min(3.6, routine * 1.3)
    if len(it["title"]) < 10:
        pen += 0.8
    return round(w + fresh + kw + cluster + body - pen, 2)


def apply_rule_scores(items: list[dict], keywords: list[str], now_ts: int) -> list[dict]:
    for it in items:
        text = it["title"] + " " + (it.get("summary") or "")
        it["_routine"] = sum(1 for r in ROUTINE_RE if r.search(text))
        it["_kw_hits"] = sum(1 for k in keywords if k and k.lower() in text.lower())
        it["_ad"] = bool(AD_RE.search(it["title"]))
        it["_tutorial"] = bool(TUTORIAL_RE.search(it["title"]))
        cjk = len(CJK_RE.findall(it["title"]))
        it["_foreign"] = bool(cjk < 4 and len(it["title"]) > 12)
        it["rule_score"] = rule_score(it, keywords, now_ts)
    return sorted(items, key=lambda x: -x["rule_score"])


def drop_noise(items: list[dict], drop_title_pattern: str | None = None) -> list[dict]:
    """硬过滤：广告、短行情快讯、与行业毫无关系的条目；也可按行业追加标题黑名单。"""
    extra = re.compile(drop_title_pattern) if drop_title_pattern else None
    out = []
    for it in items:
        if it.get("_ad") or it.get("_tutorial"):
            continue
        if extra and extra.search(it["title"]):
            continue
        # 纯英文标题（境外源未翻译稿件）不进中文口播简报
        if it.get("_foreign"):
            continue
        body_len = len(it.get("body") or "")
        # 行情快讯/例行数据：短句播报才丢；长文分析保留
        if it.get("_routine", 0) >= 2:
            continue
        if it.get("_routine", 0) >= 1 and body_len < 220:
            continue
        # 与行业关键词完全无关且正文很短 → 大概率跑题
        if it.get("_kw_hits", 0) == 0 and body_len < 160 and it.get("source_weight", 2) < 3:
            continue
        # 低权重快讯源里抓来的、零行业关键词的条目不进精选
        if it.get("_kw_hits", 0) == 0 and it.get("source_weight", 2) <= 1:
            continue
        out.append(it)
    return out


def _tokens(title: str) -> set:
    latin = set(re.findall(r"(?i)([A-Za-z][A-Za-z0-9\-]{2,})", title))
    zh = title
    bigrams = {zh[i:i + 2] for i in range(max(0, len(zh) - 1))}
    return latin | bigrams


def diversify(items: list[dict], n: int, max_per_topic: int = 2) -> list[dict]:
    """同一事件的重复报道最多保留 max_per_topic 条，避免一个话题占满整期。"""
    picked, topic_counts, topic_tokens = [], {}, []
    for it in items:
        tk = _tokens(it["title"])
        dup_of = None
        for i, prev in enumerate(topic_tokens):
            if not tk or not prev:
                continue
            inter = len(tk & prev)
            jac = inter / max(1, len(tk | prev))
            latin_shared = len({t for t in (tk & prev) if re.match(r"[A-Za-z]", t)})
            if jac >= 0.42 or latin_shared >= 2:
                dup_of = i
                break
        if dup_of is not None:
            if topic_counts[dup_of] >= max_per_topic:
                continue
            topic_counts[dup_of] += 1
            picked.append(it)
        else:
            topic_tokens.append(tk)
            topic_counts[len(topic_counts)] = 1
            picked.append(it)
        if len(picked) >= n:
            break
    return picked


def _norm_text(s: str) -> str:
    return re.sub(r"[\s\W_]+", "", s or "")


def _echo_title(sentence: str, title: str, th: float = 0.55) -> bool:
    """句子只是复述标题或公文文号时返回 True。"""
    ns, nt = _norm_text(sentence), _norm_text(title)
    if not ns or not nt:
        return False
    if ns.startswith(nt[:14]) or (nt[:14] and nt[:14] in ns):
        return True
    return difflib.SequenceMatcher(None, ns[:60], nt[:60]).ratio() >= th


def template_summary(it: dict, target_chars: int = 105) -> str:
    """无模型时的兜底口播稿：标题 + 正文前两句 + 来源。"""
    body = re.sub(r"^(【[^】]+】)", "", it.get("body") or it.get("summary") or "")
    body = body.strip()
    # 正文开头若重复标题，去掉避免口播念两遍
    if body.startswith(it["title"]):
        body = body[len(it["title"]):].lstrip("。，：: ") 
    sents = [s.strip() for s in re.split(r"[。！？；]", body) if len(s.strip()) > 6]
    sents = [s for s in sents if not _echo_title(s, it["title"])]
    text = it["title"].rstrip("。") + "。"
    for s in sents[:3]:
        if len(text) >= target_chars:
            break
        text += s + "。"
    if len(text) < target_chars * 0.6:
        text += f"该消息来自{it['source']}，发布时间{it['published_at'][5:16].replace('T', ' ')}。"
    return text[: target_chars + 40]


PAPER_RE = re.compile(r"(现将.{0,16}(通知如下|公告如下|印发给你们)|请.{0,10}(遵照|贯彻)执行|特此(通知|公告)|附件[：:]|以下简称|各.{0,8}单位|经.{0,8}(同意|批准)|报送|盖章|联系人|联系电话)")


EMPTY_TALK_RE = re.compile(r"(保驾护航|助力|赋能|意义重大|高质量发展|注入新动能|再上新台阶|谱写|擦亮|精准滴灌|深度融合|全面提升|持续发力|有力支撑|重要举措|积极影响|惠及更多|未来会|未来将|有助|更上一层楼)")


def _compose_insight(fact, impact, title: str) -> str:
    """把模型给的「事实」+「影响」拼成一句解读；任一段是空话或复述标题就作废。"""
    parts = []
    for raw in (fact, impact):
        s = re.sub(r"\s+", "", str(raw or "")).strip("。；，\"“”")
        s = re.sub(r"^(事实|影响|解读)[：:]", "", s)
        if not s or len(s) < 8:
            parts.append("")
            continue
        if EMPTY_TALK_RE.search(s) or s.startswith(title[:10]) or _echo_title(s, title, 0.72):
            parts.append("")
            continue
        parts.append(s[:60])
    fact, impact = parts
    if fact and impact:
        return f"{fact}。{impact}。"
    return f"{fact}。" if fact else ""


def _clean_insight(s, title: str, limit: int = 120) -> str:
    """模型给的解读：去掉空白、套话前缀、标题复述；太短、满篇空话或只是复述标题就判为无效。"""
    s = re.sub(r"\s+", "", str(s or ""))
    s = re.sub(r"^解读[：:]?", "", s).strip("。；，\"“”")
    if len(s) < 30:
        return ""
    if len(EMPTY_TALK_RE.findall(s)) >= 2:
        return ""
    if s.startswith(title[:10]) or _echo_title(s, title, 0.72):
        return ""
    return s[:limit]


def _sent_richness(s: str) -> int:
    """越具体越值得当解读：带数字、金额、时间、办理条件的句子优先。"""
    score = 2 if re.search(r"\d", s) else 0
    score += sum(1 for p in (r"(元|万元|%|％|平方米|公里|小时|工作日)", r"(补贴|标准|条件|材料|办理|申领|免费|限额)", r"(起|自\d|截至|年底|月底)") if re.search(p, s))
    return score


TOPIC_IMPACT = [
    (r"(公积金|住房|租房|保障房|公租房|买房|房贷)", "和买房、租房的钱直接相关"),
    (r"(社保|医保|养老|退休|生育|工伤|失业)", "和看病报销、养老金、每月缴费挂钩"),
    (r"(招生|学位|中考|高考|入学|幼儿园|学校|教师|课|升学)", "和孩子的入学、升学安排有关"),
    (r"(补贴|就业|招聘|创业|技能|培训|人才)", "和找工作、领补贴有关"),
    (r"(收费|价格|水价|电价|燃气|停车|物业|电梯)", "和每月的生活开销有关"),
    (r"(交通|地铁|公交|电动自行车|出行|道路)", "和日常出行规则有关"),
    (r"(垃圾|环境|污水|噪声|空气)", "和居住环境、社区管理有关"),
]


def _topic_impact(title: str) -> str:
    for pat, tip in TOPIC_IMPACT:
        if re.search(pat, title):
            return tip
    return "具体条款和办理方式在原文里"


def template_insight(it: dict, limit: int = 110) -> str:
    """没拿到模型解读时的兜底：从正文里挑一句最具体的中文句子，挑不到就按主题给一句影响提示。"""
    body = re.sub(r"^(【[^】]+】)", "", it.get("body") or it.get("summary") or "").strip()
    if body.startswith(it["title"]):
        body = body[len(it["title"]):].lstrip("。，：: ")
    sents = []
    for s in re.split(r"[。！？；]", body):
        s = s.strip()
        if not (8 < len(s) <= 70):
            continue
        if _echo_title(s, it["title"]) or PAPER_RE.search(s):
            continue
        cjk = len(CJK_RE.findall(s))
        if cjk / max(1, len(s)) < 0.6:  # 指标/英文堆叠的句子不适合当解读
            continue
        sents.append(s)
    if sents:
        return "简单说，" + max(sents, key=_sent_richness)[:limit] + "。"
    summary = re.sub(r"\s+", " ", it.get("summary") or "").strip()
    if summary and len(summary) >= 20 and not _echo_title(summary, it["title"], 0.45):
        return "简单说，" + summary[:90] + "。"
    return f"这条是{it['source']}的最新发布，{_topic_impact(it['title'])}。"


INSIGHT_TPL = """新闻标题：{title}
来源：{source}
正文节选：{text}

请用两句大白话解释这条新闻，读者是没有专业背景的普通人：
fact：发生了什么，不超过40字，写清谁做了什么、从什么时候开始或生效，有数字就带上；
impact：对读者有什么具体影响，不超过40字，点名具体人群和具体方面（钱、办事、上学、就业、上班、投资）。
不要复述标题；不要"助力/赋能/有积极影响/惠及更多人/未来会更好"这类空话；不要编造数字。
只输出 JSON：{{"fact":"...","impact":"..."}}"""


def _parse_pairs(content: str) -> dict:
    """单条解读调用可能返回不带 items 的 JSON，这里宽松取值。"""
    s = content[content.find("{"):] if "{" in content else content
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    out = {}
    for k in ("fact", "impact"):
        m = re.search(rf'"{k}"\s*:\s*"([^"]*)"', s)
        if m:
            out[k] = m.group(1)
    return out


def ollama_insight(items: list[dict], cfg: dict, log=print) -> list[dict]:
    """逐条补解读：一次只问一条，小模型最容易答得具体。已有效的条目跳过。"""
    llm = cfg["llm"]
    if not llm.get("insight_enabled", True):
        return items
    model = llm.get("_active_model") or pick_model(llm["base_url"], llm["model"], llm.get("fallback_models", []))
    if not model:
        return items
    todo = [it for it in items if not _clean_insight(it.get("insight"), it["title"])]
    for it in todo[: llm.get("insight_max_items", 12)]:
        prompt = INSIGHT_TPL.format(
            title=it["title"], source=it["source"],
            text=(it.get("body") or it.get("summary") or "")[: llm.get("max_chars_per_item", 300)])
        body = {"model": model,
                "messages": [{"role": "system", "content": "你是中文编辑，只输出 JSON。"},
                             {"role": "user", "content": prompt}],
                "stream": False, "format": "json",
                "options": {"temperature": 0.2, "num_ctx": 6144, "num_predict": 240, "top_p": 0.9}}
        try:
            r = requests.post(f"{llm['base_url']}/api/chat", json=body,
                              timeout=llm.get("insight_timeout_s", 60))
            r.raise_for_status()
            pairs = _parse_pairs((r.json().get("message") or {}).get("content", ""))
            ins = _clean_insight(_compose_insight(pairs.get("fact"), pairs.get("impact"), it["title"]),
                                 it["title"])
            if ins:
                it["insight"] = ins
        except Exception as e:  # noqa: BLE001
            log(f"    [解读] {type(e).__name__}: {str(e)[:60]}")
            break
    return items


def ensure_insight(items: list[dict], log=print, cfg: dict | None = None) -> list[dict]:
    """保证每条都有解读：先逐条问模型，仍没有就用正文里最具体的一两句兜底。"""
    if items and cfg:
        ollama_insight(items, cfg, log)
    missed = 0
    for it in items:
        ins = _clean_insight(it.get("insight"), it["title"])
        if ins:
            it["insight"] = ins
        else:
            it["insight"] = template_insight(it)
            missed += 1
    if missed:
        log(f"    [解读] {missed} 条走模板兜底")
    return items


# ---------------- 本地大模型（Ollama） ----------------
def ollama_models(base_url: str) -> list[str]:
    try:
        r = requests.get(f"{base_url}/api/tags", timeout=5)
        r.raise_for_status()
        return [m["name"] for m in r.json().get("models", [])]
    except Exception:
        return []


def pick_model(base_url: str, preferred: str, fallbacks: list[str]) -> str | None:
    have = ollama_models(base_url)
    if not have:
        return None
    for m in [preferred] + list(fallbacks):
        for h in have:
            if h == m or h.split(":")[0] == m.split(":")[0] and h.endswith(m.split(":")[-1]):
                return h
    # 兼容：优先 7b，其次任何 qwen
    for h in have:
        if "qwen" in h and ("7b" in h):
            return h
    for h in have:
        if "qwen" in h:
            return h
    return have[0]


PROMPT_SYS = (
    "你是中文科技与财经媒体的主编。任务是从候选新闻中挑出当日最重要的几条，"
    "判断标准依次为：行业重大性（技术/产品/政策/资本的实质进展）、"
    "趋势指向性（能否说明行业未来方向）、影响面（是否波及产业链或大量用户）、可验证性（有明确主体与数据）。"
    "严格输出 JSON，不要任何解释性文字。"
)


def loads_lenient(content: str) -> dict:
    """小模型偶尔输出被截断或带尾逗号的 JSON，这里逐级补救。"""
    s = content[content.find("{"):]
    for suffix in ["", "}]}", "}]", "}}}", "}}]", "]", "}}", "}"]:
        try:
            obj = json.loads(s + suffix)
            if isinstance(obj, dict) and "items" in obj:
                return obj
            if isinstance(obj, dict) and "items" not in obj:
                continue
        except Exception:
            pass
    # 最后手段：逐个抽出完整对象
    items = []
    for m in re.finditer(r'\{[^{}]*?"id"[^{}]*?\}', s):
        try:
            items.append(json.loads(m.group(0)))
        except Exception:
            continue
    return {"items": items}

PROMPT_TPL = """行业：{industry}
今天日期：{date}
需要挑选 {n} 条，候选如下（JSON）：
{candidates}

任务：
1) 对每条候选给出 0-100 的重要性评分（行业重大性、趋势指向、影响面、可验证性），
   然后选出最重要的 {n} 条（候选不足 {n} 条时全部选出），同一事件不要重复选。
2) 给选中的每条写两句给普通读者看的话：
   fact：发生了什么，不超过40字，写清谁、做了什么、什么时候开始或生效，有数字就带上；
   impact：跟我有什么关系，不超过40字，必须点名具体人群和具体方面（钱、办事、上学、就业、上班、投资），
           例如"外卖骑手、自由职业者可以自己开户缴存，买房时按缴存额算公积金贷款额度"。
   不要复述标题；不要"有积极影响/惠及更多人/未来会更好/助力/赋能/意义重大"这类空话；不要编造数字。

输出格式（严格 JSON，不要解释）。t 必须是候选的 t 值原样复制：
{{"items":[{{"id":"候选id","t":"候选t","score":85,"reason":"18字内理由","is_trend":true,"fact":"发生了什么","impact":"跟我有什么关系"}}]}}"""


def ollama_rank(items: list[dict], industry: str, n: int, cfg: dict, log=print) -> tuple[list[dict], str | None]:
    """返回 (精排结果, 使用的模型名)；失败返回 ([], None)。"""
    llm = cfg["llm"]
    model = llm.get("_active_model") or pick_model(llm["base_url"], llm["model"], llm.get("fallback_models", []))
    if not model:
        return [], None
    cands = items[: llm.get("max_candidates", 16)]
    payload = [{
        "id": it["id"], "t": it["title"][:10], "title": it["title"], "source": it["source"],
        "time": it["published_at"][5:16].replace("T", " "),
        "text": (it.get("body") or it.get("summary") or "")[: llm.get("max_chars_per_item", 300)],
    } for it in cands]
    prompt = PROMPT_TPL.format(
        industry=industry, date=datetime.now().strftime("%Y年%m月%d日"), n=n,
        candidates=json.dumps(payload, ensure_ascii=False),
    )
    body = {
        "model": model,
        "messages": [{"role": "system", "content": PROMPT_SYS}, {"role": "user", "content": prompt}],
        "stream": False, "format": "json",
        "options": {"temperature": 0.2, "num_ctx": 6144, "num_predict": 900, "top_p": 0.9},
    }
    t0 = time.time()
    try:
        r = requests.post(f"{llm['base_url']}/api/chat", json=body, timeout=llm.get("timeout_s", 75))
        r.raise_for_status()
        content = (r.json().get("message") or {}).get("content", "")
        data = loads_lenient(content)
        picked = data.get("items") or []
    except Exception as e:
        log(f"    [LLM] 失败 {type(e).__name__}: {str(e)[:90]}")
        return [], None
    if not picked:
        log("    [LLM] 返回空")
        return [], None

    by_id = {it["id"]: it for it in items}
    out, used = [], set()
    for p in picked:
        # 小模型常把 id 和理由写错位，优先用标题前 10 字匹配，再退回 id
        it = None
        t = str(p.get("t") or "")[:10]
        if t:
            for cand in items:
                if cand["title"][:10] == t and cand["id"] not in used:
                    it = cand
                    break
        if it is None:
            it = by_id.get(str(p.get("id")))
        if not it or it["id"] in used:
            continue
        used.add(it["id"])
        it["final_score"] = float(p.get("score") or 0)
        it["reason"] = re.sub(r"\s+", "", str(p.get("reason") or ""))[:22]
        it["summary_script"] = ""  # 口播稿交给本地模板，长度可控、时长稳定
        it["is_trend"] = bool(p.get("is_trend"))
        it["insight"] = _clean_insight(
            _compose_insight(p.get("fact"), p.get("impact"), it["title"]), it["title"])
        out.append(it)
    out.sort(key=lambda x: -x["final_score"])
    log(f"    [LLM] {model} 用时 {time.time()-t0:.1f}s，入选 {len(out)} 条")
    return out[:n], model


def build_scripts(items: list[dict], n_target: int, script_budget_chars: int) -> list[dict]:
    """把口播稿字数按条数动态分配，保证总时长贴近目标；优先用大白话解读当稿子。"""
    per = max(70, script_budget_chars // max(1, len(items)))
    for it in items:
        ins = _clean_insight(it.get("insight"), it["title"])
        s = ins if len(ins) >= 40 else re.sub(r"\s+", "", it.get("summary_script") or "")
        # 太短会导致整期视频被压短，短于目标 75% 就退回模板稿
        if len(s) < per * 0.75:
            s = template_summary(it, per)
        it["summary_script"] = s[: per + 50]
    return items
