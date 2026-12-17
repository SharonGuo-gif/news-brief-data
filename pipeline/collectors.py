# -*- coding: utf-8 -*-
"""新闻采集：RSS / 官方快讯 API / 栏目列表页 + 详情页。

统一输出 NewsItem:
{id, industry, title, url, source, source_weight, ts, published_at,
 summary, body, cluster_count, rule_score}
"""
from __future__ import annotations

import hashlib
import html as ihtml
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse

import feedparser
import requests
from bs4 import BeautifulSoup

TZ = timezone(timedelta(hours=8))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

DATE_RE = re.compile(r"(20\d{2})[-/年.](\d{1,2})[-/月.](\d{1,2})")
DATETIME_RE = re.compile(r"(20\d{2})-(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})")
MD_RE = re.compile(r"(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})")

# 页面里的分享/版权/导航噪音
NOISE_RES = [
    re.compile(r"分享到[：:]?.{0,120}?(朋友圈|扫一扫|分享)"),
    re.compile(r"打开微信.{0,40}扫一扫.{0,40}"),
    re.compile(r"微信\s*微博\s*QQ.{0,60}"),
    re.compile(r"责任编辑[：:]?[^。；\s]{0,20}"),
    re.compile(r"责编[：:]?[^。；\s]{0,20}"),
    re.compile(r"作者[：:]?[^。；\s]{0,20}"),
    re.compile(r"听新闻"),
    re.compile(r"(本文|文章)来源[：:]?[^。；\s]{0,20}"),
    re.compile(r"^\s*\S{0,12}\s*20\d{2}-\d{2}-\d{2}\s*\d{1,2}:\d{2}(:\d{2})?\s*"),
    re.compile(r"免责声明.{0,120}"),
    re.compile(r"相关阅读.{0,80}"),
    re.compile(r"本文仅代表作者.{0,80}"),
    re.compile(r"未经授权.{0,60}"),
    re.compile(r"扫码.{0,30}(关注|下载|加入)"),
]
P_SKIP_RE = re.compile(r"(分享|扫一扫|责任编辑|版权|免责|相关阅读|扫码|广告|登录|注册|APP下载|返回首页)")


def now_ts() -> int:
    return int(time.time())


def ts_to_iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, TZ).isoformat()


SITE_NOISE = [
    r"\s*[-–—_|]{1,2}\s*(广州市人民政府门户网站|广东省人民政府门户网站).*$",
    r"\s*(广州市人民政府门户网站|广东省人民政府门户网站)\s*$",
    r"\s*[-–—_|]{1,2}\s*(快科技|IT之家|新浪财经|华尔街见闻).*$",
    r"\s*(快科技|IT之家|新浪财经|华尔街见闻|爱集微|半导体行业观察)\s*$",
]


def clean(text: str, limit: int | None = None) -> str:
    if not text:
        return ""
    text = BeautifulSoup(ihtml.unescape(str(text)), "lxml").get_text(" ")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit] if limit else text


def clean_title(title: str) -> str:
    """标题去站点后缀、去尾部标点。"""
    t = clean(title)
    for pat in SITE_NOISE:
        t = re.sub(pat, "", t).strip()
    t = re.sub(r"[。．\s]+$", "", t)
    return t.strip()


def make_id(url: str, title: str) -> str:
    return hashlib.sha1((url or title).encode("utf-8")).hexdigest()[:10]


def session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7"})
    return s


SESS = session()


def http_get(url: str, cfg: dict, retries: int | None = None) -> requests.Response | None:
    retries = cfg.get("retries", 2) if retries is None else retries
    for i in range(retries + 1):
        try:
            r = SESS.get(url, timeout=(cfg.get("connect_timeout", 12), cfg.get("read_timeout", 20)))
            r.raise_for_status()
            return r
        except Exception:
            if i == retries:
                return None
            time.sleep(1.5 * (i + 1))
    return None


def parse_time(text: str, ref_ts: int | None = None) -> int:
    """从文本中取发布时间，失败返回 ref_ts 或当前时间。"""
    ref_ts = ref_ts or now_ts()
    if not text:
        return ref_ts
    m = DATETIME_RE.search(text)
    if m:
        try:
            y, mo, d, h, mi = map(int, m.groups())
            return int(datetime(y, mo, d, h, mi, tzinfo=TZ).timestamp())
        except ValueError:
            pass
    m = DATE_RE.search(text)
    if m:
        try:
            y, mo, d = map(int, m.groups())
            return int(datetime(y, mo, d, 8, 0, tzinfo=TZ).timestamp())
        except ValueError:
            pass
    m = MD_RE.search(text)
    if m:
        try:
            mo, d, h, mi = map(int, m.groups())
            ref = datetime.fromtimestamp(ref_ts, TZ)
            cand = datetime(ref.year, mo, d, h, mi, tzinfo=TZ)
            if cand.timestamp() > ref_ts + 86400:
                cand = cand.replace(year=ref.year - 1)
            return int(cand.timestamp())
        except ValueError:
            pass
    return ref_ts


def feed_ts(entry) -> int:
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        v = entry.get(key)
        if v:
            try:
                return int(datetime(*v[:6], tzinfo=timezone.utc).timestamp())
            except Exception:
                pass
    return now_ts()


def parse_detail(html_text: str, url: str, ref_ts: int) -> dict:
    """详情页：标题 / 时间 / 正文。"""
    soup = BeautifulSoup(html_text, "lxml")
    for tag in soup(["script", "style", "nav", "footer", "header", "form"]):
        tag.decompose()

    title = ""
    og = soup.find("meta", attrs={"property": "og:title"})
    if og and og.get("content"):
        title = clean(og["content"])
    if not title:
        h1 = soup.find("h1")
        if h1:
            title = clean(h1.get_text(" "))
    if not title:
        t = soup.find("title")
        if t:
            title = re.split(r"[_\-|—]{1,2}", clean(t.get_text(" ")))[0].strip()
    title = re.sub(r"-?\s*广州市人民政府门户网站$", "", title).strip()
    title = clean_title(title)

    body = ""
    # 优先聚合正文段：取包含有效 <p> 最多的容器，避免抓到分享/导航块
    best_score, best_text = 0, ""
    containers = []
    for div in soup.find_all(["div", "article", "section"]):
        ident = f"{div.get('id', '')} {div.get('class', '')}".lower()
        if not any(k in ident for k in ("content", "article", "zoom", "text", "detail", "main")):
            continue
        ps = [clean(p.get_text(" ")) for p in div.find_all("p")]
        ps = [p for p in ps if len(p) >= 12 and not P_SKIP_RE.search(p)]
        text = " ".join(ps)
        if len(text) > best_score:
            best_score, best_text = len(text), text
        containers.append(div)

    if best_score >= 120:
        body = best_text
    else:
        ps = [clean(p.get_text(" ")) for p in soup.find_all("p")]
        ps = [p for p in ps if len(p) >= 12 and not P_SKIP_RE.search(p)]
        joined = " ".join(ps)
        if len(joined) >= 120:
            body = joined
        else:
            for div in containers:
                txt = clean(div.get_text(" "))
                if len(txt) > len(body) and len(txt) < 20000:
                    body = txt
    if not body:
        body = clean(soup.get_text(" "))[:1500]

    for r in NOISE_RES:
        body = r.sub(" ", body)
    body = re.sub(r"\s+", " ", body).strip().strip("|-–— ") 

    # 时间：优先带"发布日期/成文日期"标记
    raw = soup.get_text(" ")
    m = re.search(r"(?:成文日期|发布日期|发布时间|发布机构)[^0-9]{0,12}(20\d{2}[-/年.]\d{1,2}[-/月.]\d{1,2}[\s\d:]*)", raw)
    ts = parse_time(m.group(1), ref_ts) if m else parse_time(raw, ref_ts)

    summary = body[:220]
    return {"title": title, "ts": ts, "body": body[:1200], "summary": summary}


def collect_rss(src: dict, cfg: dict, industry: str) -> list[dict]:
    r = http_get(src["url"], cfg)
    if not r:
        raise RuntimeError("请求失败")
    feed = feedparser.parse(r.content)
    if not feed.entries:
        raise RuntimeError("feed 无条目")
    out = []
    filters = src.get("title_filter") or []
    for e in feed.entries:
        title = clean_title(e.get("title"))
        link = e.get("link") or ""
        if not title or not link:
            continue
        if filters and not any(k.lower() in title.lower() for k in filters):
            continue
        body = clean(e.get("summary") or e.get("description") or "", 600)
        ts = feed_ts(e)
        out.append({
            "id": make_id(link, title), "industry": industry, "title": title, "url": link,
            "source": src["name"], "source_weight": src.get("weight", 2), "ts": ts,
            "published_at": ts_to_iso(ts), "summary": body[:220], "body": body,
        })
    return out


def collect_wscn(src: dict, cfg: dict, industry: str) -> list[dict]:
    r = http_get(src["url"], cfg)
    if not r:
        raise RuntimeError("请求失败")
    data = r.json()
    items = (data.get("data") or {}).get("items") or []
    out = []
    for it in items:
        title = clean_title(it.get("title") or "")
        text = clean(it.get("content_text") or "")
        if not text:
            continue
        if not title:
            title = text[:60]
        uri = it.get("uri") or ""
        content = it.get("content") if isinstance(it.get("content"), dict) else {}
        if not uri:
            uri = content.get("uri") or ""
        url = uri if str(uri).startswith("http") else f"https://wallstreetcn.com/livenews/{it.get('id')}"
        ts = int(it.get("display_time") or now_ts())
        out.append({
            "id": make_id(url, title), "industry": industry, "title": title, "url": url,
            "source": src["name"], "source_weight": src.get("weight", 2), "ts": ts,
            "published_at": ts_to_iso(ts), "summary": text[:220], "body": text[:600],
        })
    return out


def collect_sina7x24(src: dict, cfg: dict, industry: str) -> list[dict]:
    r = http_get(src["url"], cfg)
    if not r:
        raise RuntimeError("请求失败")
    data = r.json()
    feed = (((data.get("result") or {}).get("data") or {}).get("feed") or {}).get("list") or []
    out = []
    for it in feed:
        raw = clean(it.get("rich_text") or "")
        if not raw:
            continue
        m = re.match(r"【(.+?)】(.+)", raw)
        title = m.group(1) if m else raw[:60]
        body = raw
        ext = it.get("ext") if isinstance(it.get("ext"), dict) else {}
        url = it.get("docurl") or ext.get("docurl") or ""
        if not url:
            url = f"https://finance.sina.com.cn/7x24/{it.get('id')}"
        ts = parse_time(it.get("create_time") or "", now_ts())
        out.append({
            "id": make_id(url, title), "industry": industry, "title": clean_title(title), "url": url,
            "source": src["name"], "source_weight": src.get("weight", 2), "ts": ts,
            "published_at": ts_to_iso(ts), "summary": body[:220], "body": body[:600],
        })
    return out


def collect_html_list(src: dict, cfg: dict, industry: str) -> list[dict]:
    r = http_get(src["url"], cfg)
    if not r:
        raise RuntimeError("请求失败")
    if src.get("encoding"):
        r.encoding = src["encoding"]
    soup = BeautifulSoup(r.text, "lxml")
    pat = re.compile(src["link_pattern"])
    seen, links = set(), []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        full = urljoin(src["url"], href)
        if not pat.search(full) and not pat.search(href):
            continue
        if full in seen:
            continue
        seen.add(full)
        title = clean(a.get("title") or a.get_text(" "))
        if len(title) < 8:
            title = (clean(a.get("title") or "") or title)
        links.append({"url": full, "title": title})
        if len(links) >= cfg.get("detail_limit_per_source", 10):
            break

    def fetch_one(link):
        rr = http_get(link["url"], cfg)
        if not rr:
            return None
        try:
            rr.encoding = src.get("encoding") or rr.apparent_encoding
            d = parse_detail(rr.text, link["url"], now_ts())
        except Exception:
            return None
        title = d["title"] or link["title"]
        title = clean_title(title)
        if len(title) < 6:
            return None
        return {
            "id": make_id(link["url"], title), "industry": industry, "title": title,
            "url": link["url"], "source": src["name"], "source_weight": src.get("weight", 2),
            "ts": d["ts"], "published_at": ts_to_iso(d["ts"]),
            "summary": d["summary"], "body": d["body"],
        }

    out = []
    with ThreadPoolExecutor(max_workers=cfg.get("detail_workers", 8)) as ex:
        for item in ex.map(fetch_one, links):
            if item:
                out.append(item)
    if not out:
        raise RuntimeError("未解析到文章")
    return out


COLLECTORS = {
    "rss": collect_rss,
    "wscn": collect_wscn,
    "sina7x24": collect_sina7x24,
    "html_list": collect_html_list,
}


def collect_industry(industry: str, ind_cfg: dict, cfg: dict, log=print) -> tuple[list[dict], list[str]]:
    errors = []
    buckets: list[list[dict]] = []
    for src in ind_cfg["sources"]:
        fn = COLLECTORS[src["type"]]
        t0 = time.time()
        try:
            items = fn(src, cfg["collect"], industry)
            buckets.append(items)
            log(f"    [OK] {src['name']:<12} {len(items):>3} 条 {time.time()-t0:.1f}s")
        except Exception as e:
            errors.append(f"{src['name']}: {e}")
            log(f"    [FAIL] {src['name']:<10} {e} {time.time()-t0:.1f}s")
    merged = [it for b in buckets for it in b]
    return merged, errors
