# -*- coding: utf-8 -*-
"""生成通俗、结构固定的「这条到底在说什么」：
发生了什么（一条事实）+ 跟我有什么关系（一条具体影响）。
不依赖大模型，保证每条都能看懂、不会出现残缺摘录或空话。
"""
from __future__ import annotations

import re

NOISE_SENT_RE = re.compile(
    r"(免责声明|版权声明|未经授权|转载|扫码|关注公众号|点击查看|下载APP|相关阅读|"
    r"责任编辑|责编|本文来源|文章来源|图片来源|原标题|海量资讯|精准解读|"
    r"新浪财经APP|第一财经广告合作|文章作者|记者\s*[丨|：:]|编辑\s*[丨|：:]|"
    r"^(?:郭晋晖|杜卿卿|陈益刊|郑娜)\b)"
)
BYLINE_RE = re.compile(r"^(?:[^。！？\s]{0,12}\s*[丨|]\s*[^。！？\s]{0,12}\s*)+")
LEAD_SOURCE_RE = re.compile(
    r"^(?:IT之家|快科技|新浪财经|华尔街见闻|智东西|证券时报|第一财经|财联社|界面新闻|"
    r"澎湃新闻|广州市人民政府|广东省人民政府|南方日报|广州日报|羊城晚报|每经|每日经济新闻)"
    r"[^。！？]{0,30}?(?:消息|报道|发布|讯|电)[，,：:]\s*"
)
LEAD_FILLER_RE = re.compile(
    r"^(?:具体来看|据介绍|官方介绍称|官方表示|据悉|值得一提的是|值得注意的是|"
    r"资料显示|公开资料显示|此前|近日|昨日|今日|今天|日前|目前|其中)[，,：:]\s*"
)
NOTE_RE = re.compile(r"[（(](?:IT之家注|注|编辑|记者|图片来源|图源)[：:][^）)]{0,120}[）)]")
SENT_SPLIT_RE = re.compile(r"[。！？!?；;]+")
ACTION_RE = re.compile(r"(发布|推出|上线|宣布|开源|实施|印发|生效|启动|公布|完成|获批|收购|融资|合作|搭载|采用|支持|新增|调整|裁员|下调|上调|上涨|下降|增长|签署|落地|举行|召开)")
DATE_RE = re.compile(r"(20\d{2}年|\d{1,2}月\d{1,2}日|\d{1,2}月\d{1,2}号)")


def _clean_body(text: str) -> str:
    from copyfmt import _clean_plain
    t = _clean_plain(text or "")
    t = BYLINE_RE.sub("", t)
    t = NOTE_RE.sub("", t)
    t = re.sub(r"\s*[▪■◆●]\s*", " ", t)
    return t.strip()


def _strip_lead(s: str) -> str:
    s = s.strip("，,。；;：: ")
    for _ in range(2):
        old = s
        s = LEAD_SOURCE_RE.sub("", s)
        s = LEAD_FILLER_RE.sub("", s)
        s = re.sub(r"^第[一二三四五六七八九十\d]+条(?:叫|是|称)?[：，,]?\s*", "", s)
        s = re.sub(r"^[（(【\[][^）)】\]]{0,22}[）)】\]][，,：:]?\s*", "", s)
        if s == old:
            break
    return s.strip("，,。；;：: \"”’'‘ ")


def _norm_cmp(s: str) -> str:
    return re.sub(r"[\s\W_]+", "", s or "")


def _bigrams(s: str) -> set[str]:
    z = _norm_cmp(s)
    return {z[i:i + 2] for i in range(max(0, len(z) - 1))} | set(re.findall(r"[A-Za-z][A-Za-z0-9.+-]{1,}", z))


def _title_overlap(s: str, title: str) -> float:
    tb, sb = _bigrams(title), _bigrams(s)
    if not tb or not sb:
        return 0.0
    return len(tb & sb) / len(tb)


def _title_echo(s: str, title: str) -> bool:
    ns, nt = _norm_cmp(s), _norm_cmp(title)
    if not ns or not nt:
        return False
    if ns in nt and len(ns) >= 10:
        return True
    if nt in ns and len(nt) >= 12:
        return True
    return ns[:16] == nt[:16]


def _cut_long(s: str, limit: int = 112) -> str:
    s = s.strip("，,。；;：: ")
    if len(s) <= limit:
        return s
    cut = max(s.rfind("，", 0, limit), s.rfind("；", 0, limit), s.rfind(",", 0, limit))
    if cut >= 38:
        return s[:cut].rstrip("，,；;：: ") + "。"
    return s[:limit].rstrip("，,。；;：: ") + "。"


def _score_sentence(s: str, idx: int, title: str) -> float:
    sc = 0.8 if idx == 0 else 0.0
    sc += 3.0 if ACTION_RE.search(s) else 0.0
    # 有具体数字但不是只有日期时，加分更多
    if re.search(r"\d", s):
        sc += 2.0 if not DATE_RE.fullmatch(s.strip("，,。 ")) else 0.8
    sc += 4.0 * _title_overlap(s, title)
    if 14 <= len(s) <= 130:
        sc += 2.0
    elif len(s) > 150:
        sc -= 1.5
    elif len(s) < 10:
        sc -= 2.5
    if re.search(r"(元|万元|亿元|%|％|倍|亿|万|月|日|年|起|截至|最高|最低|超过|突破)", s):
        sc += 1.2
    if re.search(r"(记者|作者|编辑|小编|网友|评论区|原标题|APP|公众号|受访|会上表示|这名用户|该用户|该名|玩家表示|他表示|她表示|记者了解到|主旨演讲|发表了.{0,8}演讲|圆桌对话|致辞)", s):
        sc -= 3.0
    if s.startswith(("《", "（", "(")) and "政策解读" in s:
        sc -= 3.0
    if re.search(r"(有利于|助力|赋能|高质量发展|意义重大|重要举措|指导思想|基本原则|总体要求|开创新局面|谱写)", s):
        sc -= 2.0
    if _title_echo(s, title):
        sc -= 2.5
    return sc


def _title_fact(title: str) -> str:
    t = re.sub(r"\s+", " ", title or "").strip()
    t = re.sub(r"^【[^】]{0,20}】\s*", "", t).strip()
    t = re.sub(r"\s*(?:政策解读|解读)\s*$", "", t).strip()
    m = re.search(r"关于印发(.+?)的通知", t)
    if m:
        name = m.group(1).strip()
        return f"广州市人民政府印发《{name}》，要求相关部门组织实施。"
    m = re.search(r"《([^》]+)》", t)
    if m and ("政策" in title or "规划" in title or "方案" in title or "办法" in title or "通知" in title):
        return f"广州发布《{m.group(1)}》，明确相关工作的安排和要求。"
    return t or title


def extract_fact(title: str, body: str, source: str = "") -> str:
    raw = _clean_body(body)
    if title and raw.startswith(title):
        raw = raw[len(title):].lstrip("：:，, ")
    sents = []
    for i, part in enumerate(SENT_SPLIT_RE.split(raw)):
        s = _strip_lead(part.strip())
        if len(s) < 8 or NOISE_SENT_RE.search(s):
            continue
        if "印发给你们" in s or "请认真组织实施" in s:
            continue
        if re.fullmatch(r"[\d\s\-—–:：.,，%％]+", s):
            continue
        sents.append((i, s))
    best_pair, best_sc = None, -1e9
    for idx, (orig_i, s) in enumerate(sents[:10]):
        sc = _score_sentence(s, idx, title)
        if sc > best_sc:
            best_sc, best_pair = sc, s
    # 如果正文第一句只是观点/空话，或者整段都是无关内容，就用标题做事实句
    if best_pair and best_sc >= 4.8 and _title_overlap(best_pair, title) >= 0.04:
        fact = _cut_long(best_pair)
    elif title.strip():
        fact = _title_fact(title)
    else:
        fact = _cut_long(best_pair or "")
    fact = re.sub(r"\s+", " ", fact).strip("，,。；;：: ")
    if len(fact) < 8:
        fact = _title_fact(title)
    # 截断后不能只剩日期/连词这种半截话，遇到就退回标题
    if re.search(r"(?:\d{1,2}月\d{1,2}日|\d{4}年|等|及|和|与|的|[（(《、：:；;，,])$", fact):
        fact = _title_fact(title)
    if fact and fact[-1] not in "。！？":
        fact += "。"
    return fact


IMPACT_RULES = {
    "广州政策": [
        (r"(公积金|住房|租房|保障房|公租房|买房|房贷)", "对在广州买房、租房或还房贷的人来说，要留意额度、利率和办理条件的变化。"),
        (r"(社保|医保|养老|退休|生育|工伤|失业)", "对在广州上班、看病报销或领养老金的人来说，要留意缴费标准、报销比例和办理时间。"),
        (r"(招生|学位|中考|高考|入学|幼儿园|学校|教师|升学)", "家里有孩子上学的人要留意报名时间、学区范围和录取条件。"),
        (r"(补贴|补助|就业|招聘|创业|技能|培训|人才|职称|奖励|人社|人力资源和社会保障)", "在广州工作、找工作、评职称或创业的人，可以留意自己是否符合申领条件，注意截止时间。"),
        (r"(收费|价格|水价|电价|燃气|停车|物业|电梯|公交|地铁|交通|出行|道路|市政)", "日常在广州通勤和生活的人，要留意新规的生效时间和收费标准。"),
        (r"(医疗|医院|卫生|托育|养老|残疾人|社区|志愿服务)", "在广州生活或关心社区服务的人，可以留意服务覆盖范围和参与方式。"),
        (r"(产业|企业|项目|投资|招商|园区|制造业|服务业)", "在广州做生意、工作或关注本地产业的人，可以留意后续项目和扶持政策。"),
    ],
    "财经": [
        (r"(地方债|专项债|提前偿还|提前还债|债务)", "关注地方财政和债券市场的人可以留意，这类操作会影响地方债供给和理财、债券基金的配置。"),
        (r"(光伏|新能源|储能|风电|电力|能源)", "关注新能源产业或相关股票、基金的人，可以留意后续订单和海外市场变化。"),
        (r"(加息|降息|利率|存款|贷款|国债|债券|央行|美联储|欧央行|英国央行)", "有存款、房贷或买理财、基金的人要留意利率变化，可能影响收益和贷款成本。"),
        (r"(股市|A股|港股|美股|IPO|上市|证监会|涨停|跌停|券商|基金|纳斯达克|标普|道指)", "炒股或买基金的人要留意相关板块波动，普通投资者不要只看一条消息就追涨杀跌。"),
        (r"(汇率|人民币|美元|欧元|日元|出口|外贸|关税|跨境电商)", "做外贸、海淘或持有外币资产的人，要留意汇率和成本的变化。"),
        (r"(美国|司法部|调查|诉讼|犯罪|起诉|英伟达|黄仁勋|马斯克|特朗普)", "关注美股、相关公司或海外市场的人，可以留意事件后续进展和股价波动。"),
        (r"(物价|CPI|通胀|消费|零售|PMI|经济|GDP|就业|失业|政治局|财政|减税|降费)", "关心收入、物价和找工作的人，可以留意后续政策落地和经济数据的变化。"),
        (r"(黄金|原油|大宗|油价|金价)", "买黄金、关心油价或开车的人，要留意价格波动带来的成本变化。"),
    ],
    "AI": [
        (r"(机器人|具身|自动驾驶|汽车|工厂|制造)", "关注机器人和智能汽车的人，可以留意这些能力什么时候真正落地到产品和真实场景。"),
        (r"(手机|电脑|PC|端侧|本地|推理|模型|开源|参数|智能体|Agent)", "写代码、做 AI 开发或常用 AI 工具的人，后续可能用到更强、更便宜或更快的模型与功能。"),
        (r"(芯片|算力|GPU|数据中心|服务器|HBM|光模块|存储|制程|晶圆)", "关注算力产业链或 AI 成本的人，可以留意芯片交付、算力价格和相关公司业绩的变化。"),
    ],
    "硬件": [
        (r"(电动车|新能源车|动力电池|退役电池|4S店|汽修|充电桩)", "开新能源车或准备买电动车的人，要留意电池维修、更换成本和质保政策的变化。"),
        (r"(汽车|车型|SUV|轿车|宝马|保时捷|特斯拉|比亚迪|蔚来|小鹏|理想|本田|丰田|奔驰|奥迪)", "关注汽车市场的人，可以留意新车上市时间、售价和配置变化。"),
        (r"(DPU|网卡|服务器|数据中心|GPU|光模块)", "做服务器、数据中心或网络设备的人，可以留意这类芯片后续量产和性能表现。"),
        (r"(手机|处理器|芯片|屏幕|电池|快充|摄像|影像|笔记本|电脑|平板|VR|AR|耳机|手表)", "想换手机、电脑或数码产品的人，后续可能会在性能、续航和价格上感受到变化。"),
        (r"(存储|内存|SSD|闪存|HBM|涨价|缺货|产能|代工|晶圆|制程|封装)", "买电脑、手机或存储设备的人要留意价格变化，相关供应链公司也会受到影响。"),
        (r"(小米|华为|苹果|OPPO|vivo|荣耀|三星|高通|联发科|英伟达|AMD|英特尔|美光|海力士|台积电)", "关注数码新品的人，可以留意这些产品什么时候发布，以及最终售价和国内是否上市。"),
    ],
}


def _industry_default(industry: str) -> str:
    if industry == "AI":
        return "关注 AI 产品和开发工具的人，可以留意这项能力什么时候落地、是否免费或收费。"
    if industry == "财经":
        return "关心收入、投资或日常开销的人，可以留意后续政策落地和市场反应。"
    if industry == "硬件":
        return "关注数码新品或硬件供应链的人，可以留意产品上市时间和价格变化。"
    if industry == "广州政策":
        return "在广州生活、工作或办事的人，可以留意这项政策或服务的适用对象、办理时间和方式。"
    return "普通读者可以留意后续落地时间和实际影响。"


def extract_impact(title: str, body: str, industry: str = "") -> str:
    rules = IMPACT_RULES.get(industry) or []
    if not rules:
        for rr in IMPACT_RULES.values():
            rules += rr
    if industry == "广州政策" and re.search(r"(规划|行动方案|办法|条例)", title) and not re.search(r"(补贴|申报|公积金|社保|医保|招生|收费|公交|地铁|住房|租房|保障房|公租房|楼盘)", title):
        return "关心广州相关领域的人，可以留意未来五年的政策方向和后续配套细则，具体办理以正式通知为准。"
    if industry == "硬件" and re.search(r"(AI|游戏|软件|模型|提示词|开发|编程)", title) and not re.search(r"(手机|电脑|笔记本|平板|芯片|处理器|显卡|耳机|手表)", title):
        return "做开发、写代码或用 AI 工具的人，可以留意这类能力后续会不会开放和降低门槛。"
    # 先按标题判断主题，再用正文前 300 字补充，避免被正文里的无关词带偏
    for text in (title, f"{title} {body[:300]}"):
        for pat, tip in rules:
            if re.search(pat, text):
                return tip
    # 跨行业的消费电子/汽车/AI 工具类兜底，避免把电视、汽车、AR 融资误说成抽象技术
    if re.search(r"(电视|手机|电脑|笔记本|平板|手表|耳机|智能眼镜|AR|VR|相机|家电|汽车|车型|SUV|轿车|宝马|保时捷|特斯拉|比亚迪|蔚来|小鹏|理想)", title):
        return "想买或关注这类产品的人，可以留意后续上市时间、售价和实际体验。"
    if industry == "硬件" and re.search(r"(AI|游戏|软件|模型|提示词|开发|编程)", title):
        return "做开发、写代码或用 AI 工具的人，可以留意这类能力后续会不会开放和降低门槛。"
    return _industry_default(industry)


def make_insight(title: str, body: str, industry: str = "", source: str = "") -> str:
    fact = extract_fact(title, body, source)
    impact = extract_impact(title, body, industry)
    return f"发生了什么：{fact}\n\n跟我有什么关系：{impact}"
