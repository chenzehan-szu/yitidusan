#!/usr/bin/env python3
"""生成：把 raw.json 里的真实回答，交给知乎直答整理成三档读法，写出 data.generated.js

用法：
  python3 pipeline/generate.py            # 全部话题
  python3 pipeline/generate.py kaoyan     # 只跑一个话题

额度：直答 100 次/日。每个话题的每个「目的」1 次调用，静默重试最多 3 次。
关键：阵营占比由真实回答条数算出，不采用模型估计的数字。
"""

import json
import math
import os
import pathlib
import re
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
API = "https://developer.zhihu.com/v1/chat/completions"
MODEL = "zhida-thinking-1p5"

PURPOSES = {
    "kaoyan": [
        ("decide", "该不该", "我还没拿定主意",
         "写成一个判断：在什么条件下值得，在什么条件下不值得。headline 必须是「如果……就……；如果……就别……」的判断句。禁止列清单，禁止解释成因。"),
        ("understand", "为什么", "我想弄明白在争什么",
         "写成一条机制链：这件事为什么会变成今天这样、三派的出发点各自从哪来。禁止出现「你应该」「建议」「不妨」，禁止给步骤。"),
        ("act", "怎么做", "我已经决定了，从哪开始",
         "写成动作序列：第一步做什么、接着做什么、怎么判断这一步做对了。headline 以动词开头。禁止再讨论值不值、要不要。"),
    ],
    "marriage": [
        ("decide", "该不该", "我还没拿定主意",
         "写成一个判断：在什么条件下值得，在什么条件下不值得。headline 必须是「如果……就……；如果……就别……」的判断句。禁止列清单，禁止说教。"),
        ("understand", "为什么", "我想弄明白在争什么",
         "写成一条机制链：这件事为什么会变成今天这样、三派的出发点各自从哪来。禁止出现「你应该」「建议」「不妨」，禁止给步骤。"),
        ("act", "怎么做", "我已经决定了，从哪开始",
         "写成动作序列：决定结婚的人第一步做什么、接着做什么、怎么判断这一步做对了。headline 以动词开头。禁止再讨论该不该结、值不值得。禁止说教。"),
    ],
    "career": [
        ("decide", "该不该", "我还没拿定主意",
         "写成一个判断：在什么条件下该选哪边，在什么条件下不该。headline 必须是「如果……就……；如果……就别……」的判断句。禁止列清单，禁止解释成因。"),
        ("understand", "为什么", "我想弄明白在争什么",
         "写成一条机制链：两条路的差别为什么会长成这样、三派的出发点各自从哪来。禁止出现「你应该」「建议」「不妨」，禁止给步骤。"),
        ("act", "怎么做", "我已经决定了，从哪开始",
         "写成动作序列：选定一边之后第一步做什么、接着做什么、怎么判断这一步做对了。headline 以动词开头。禁止再比较两条路的优劣。"),
    ],
}

LEVEL_META = [
    ("01", "所以呢", "一句话的答案，连同它成立的条件"),
    ("02", "怎么推的", "这个结论是怎么推出来的，什么时候会不成立"),
    ("03", "谁不同意", "三派各占多少，反方到底在反对什么"),
]

EXAMPLE = """{"lead":"你在权衡的不是勇气，是失败之后还剩什么。","camps":[{"name":"该走","line":"稳定工作的隐性成本比想象中高","ids":["A1","A4"]},{"name":"不该走","line":"没有客户和现金流就是拿命赌","ids":["A2","A5","A7"]},{"name":"看条件","line":"有没有第一批客户决定成败","ids":["A3","A6"]}],"band":{"source":"14 位答主，含 3 位创业者","split":"有没有现成客户，是分水岭","origin":"整篇回答可点开核对"},"levels":[{"headline":"如果只是想逃开现在的工作，创业会让你更糟；如果手上已经有一批客户，值得。","points":["一个类比：创业不是换个泳池，是跳进海里。","反常识：真正让人后悔的不是辞职，是辞职那天还没找到第一个客户。"]},{"headline":"成败不取决于你敢不敢，取决于零收入能撑多久","points":["有客户的人失败一次还能重来，没客户的人失败一次就退场了。","存款少于六个月的人，会在最不该妥协的时候去接烂活。","所以先验证有没有人愿意付钱，再谈要不要辞职。"],"note":"这个判断的前提是：你做的是靠销售驱动、能一个人起步的生意。"},{"headline":"三派吵到最后，赌的是三件不一样的东西","points":["这一层不给结论：有人在赌自己的能力，有人在赌时机，有人在赌退路。"]}]}"""

PROMPT = """你在为一个叫「一题三读」的产品整理内容：把同一个问题下的真实知乎回答，拆成三种读法——先给结论，再看依据，最后看谁不同意。

问题：{question}
读者目的：{label}（{hint}）
写这个目的的要求：{rule}

以下是真实回答，格式为 [编号] 权威等级 赞同数 | 正文节选：
{answers}

请完成两件事。

一、把这些回答按立场归成 3 个阵营。每个阵营给出：名称（不超过 6 字）、一句话概括主张（不超过 24 字）、属于该阵营的编号列表 ids。每条回答只能归入一个阵营，三派都要有回答。

二、写出三个深度的读法，都服务于「{label}」这个目的：
- 第一层：headline 是一句有判断的结论（不超过 45 字），points 两条——一条生活类比，一条反常识点。
- 第二层：headline 说清这个结论是靠什么推出来的（不超过 30 字），points 两到三条能判断对错的推理，note 写结论成立的前提。
- 第三层：headline 指出三派在哪一点上互不认同（不超过 35 字），points 一条，说清反对的人到底在反对什么。

另外给出 lead（回应读者目的的一句话，不超过 30 字）、band.source（答主与权威等级概况，不超过 22 字）、band.split（三派最关键的分歧点，不超过 20 字）、band.origin（固定写「整篇回答可点开核对」）。

【最重要的三条】
1. headline 必须是具体的判断或事实。绝对禁止出现「一句话先给结论」「拆成三步」「这里没有标准答案」「三笔账」「推理与前提」「分歧与边界」这类描述写作方式、复述档位名、或万金油式的词。读者只看 headline 就该知道结论是什么。
2. 严格按读者目的写。判断标准是：把这个目的的 headline 挪到另一个目的下面，必须显得答非所问。做不到就是没写对。
   - 「该不该」只给判断条件，形态是「如果……就……」
   - 「为什么」只给机制与成因，通篇不出现第二人称的建议
   - 「怎么做」只给动作与顺序，不再回头看值不值
3. 第三层写出的分歧必须落在与「{label}」直接相关的问题上。若读者已经决定要做，就不要再退回去讨论「要不要做」。

【示范】假设问题是「该不该辞掉稳定工作去创业」，读者目的「该不该」，合格输出长这样：
{example}

【硬性要求】
- 只输出 JSON 本体，不要解释，不要代码块标记。
- 全部中文，引号一律用「」，正文里不要出现英文双引号。
- 不编造回答里没有的观点，不写具体统计数字。

JSON 结构：
{{"lead":"...","camps":[{{"name":"...","line":"...","ids":["A1","A2"]}}],"band":{{"source":"...","split":"...","origin":"整篇回答可点开核对"}},"levels":[{{"headline":"...","points":["...","..."]}},{{"headline":"...","points":["...","...","..."],"note":"..."}},{{"headline":"...","points":["..."]}}]}}"""


def load_secret():
    env = os.environ.get("ZHIHU_ACCESS_SECRET", "").strip()
    if env:
        return env
    env_file = ROOT.parent / ".env"
    if not env_file.exists():
        sys.exit("未找到密钥：请设置环境变量 ZHIHU_ACCESS_SECRET，或在工作目录放 .env（参考 .env.example）")
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if line.startswith("ZHIHU_ACCESS_SECRET="):
            s = line.split("=", 1)[1].strip()
            if s:
                return s
    sys.exit("密钥为空")


def ask(secret, prompt):
    body = json.dumps({
        "model": MODEL, "stream": False,
        "messages": [{"role": "user", "content": prompt}],
    }).encode()
    req = urllib.request.Request(API, data=body, headers={
        "Authorization": "Bearer " + secret,
        "X-Request-Timestamp": str(int(time.time())),
        "Content-Type": "application/json",
    })
    with urllib.request.urlopen(req, timeout=180) as r:
        d = json.loads(r.read().decode("utf-8"))
    return d["choices"][0]["message"].get("content") or ""


def parse_json(text):
    t = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    i, j = t.find("{"), t.rfind("}")
    if i < 0 or j < 0:
        raise ValueError("没找到 JSON 对象")
    return json.loads(t[i:j + 1])


def ask_json(secret, prompt, tries=3):
    last = ""
    for n in range(1, tries + 1):
        try:
            raw = ask(secret, prompt)
        except Exception as e:
            print("    ! 第%d次请求失败 %s" % (n, e))
            time.sleep(2)
            continue
        try:
            return parse_json(raw)
        except Exception as e:
            last = raw
            print("    ! 第%d次 JSON 解析失败：%s" % (n, e))
            time.sleep(1.5)
    (ROOT / "_fail.log").write_text(last, encoding="utf-8")
    raise ValueError("连续 %d 次未得到合法 JSON，原文已存入 _fail.log" % tries)


def num(v):
    if isinstance(v, bool):
        return 0
    if isinstance(v, (int, float)):
        return int(v)
    m = re.search(r"\d+", str(v or ""))
    return int(m.group()) if m else 0


def proportions(camps, votes):
    """按被引用回答的赞同数取对数加权，避免单条爆款主导。"""
    weights = [0.0] * len(camps)
    for i, c in enumerate(camps):
        for aid in (c.get("ids") or []):
            n = num(str(aid).lstrip("Aa"))
            v = votes[n - 1] if 0 < n <= len(votes) else 0
            weights[i] += math.log10(1 + max(v, 0))
    total = sum(weights)
    if total <= 0:
        return [round(100 / max(1, len(camps)))] * len(camps)
    raw = [w / total * 100 for w in weights]
    pcts = [int(math.floor(x)) for x in raw]
    for i in sorted(range(len(raw)), key=lambda k: raw[k] - pcts[k], reverse=True)[:100 - sum(pcts)]:
        pcts[i] += 1
    return pcts


def build_answers_block(answers, limit=18, cut=340):
    picked = sorted(answers, key=lambda a: (-num(a.get("vote")), -num(a.get("authority"))))[:limit]
    lines = []
    for n, a in enumerate(picked, 1):
        text = re.sub(r"\s+", " ", a["text"])[:cut]
        lines.append("[A%d] 权威L%s 赞%s | %s" % (n, num(a.get("authority")) or "-", num(a.get("vote")), text))
    return "\n".join(lines), [num(a.get("vote")) for a in picked]


LEVEL_NAMES = {"一句话", "推理与前提", "分歧与边界", "所以呢", "怎么推的", "谁不同意"}
META_PHRASES = ["一句话先给", "先给结论", "拆成三步", "拆成三笔", "没有标准答案",
                "三笔账", "算三笔", "三个问题", "三条建议", "分三派"]


NON_VERB_HEAD = ("先", "如果", "你", "要", "三", "这", "那", "既然", "已经", "但", "而", "对")


def bad_headline(h, pid=""):
    h = (h or "").strip()
    if len(h) < 10:
        return True
    if h in LEVEL_NAMES:
        return True
    if pid == "act" and h.startswith(NON_VERB_HEAD):
        return True
    return any(b in h for b in META_PHRASES)


def main():
    only = sys.argv[1] if len(sys.argv) > 1 else None
    secret = load_secret()
    raw = json.loads((ROOT / "raw.json").read_text(encoding="utf-8"))
    out = []

    for topic in raw:
        if only and topic["id"] != only:
            continue
        block, votes = build_answers_block(topic["answers"])
        used = len(votes)
        named = len({(a.get("author") or "").strip() for a in sorted(
            topic["answers"], key=lambda x: (-num(x.get("vote")), -num(x.get("authority"))))[:used]
            if (a.get("author") or "").strip()})
        anon = sum(1 for a in sorted(topic["answers"], key=lambda x: (-num(x.get("vote")), -num(x.get("authority"))))[:used]
                   if not (a.get("author") or "").strip())
        purposes = []

        for pid, label, hint, rule in PURPOSES[topic["id"]]:
            print("  → %s / %s" % (topic["question"], label))
            prompt = PROMPT.format(question=topic["question"], label=label, hint=hint,
                                   rule=rule, answers=block, example=EXAMPLE)
            try:
                data = ask_json(secret, prompt)
            except Exception as e:
                print("    ! 跳过：", e)
                continue

            camps = data.get("camps") or []
            pcts = proportions(camps, votes)
            camp_out = [{"name": (c.get("name") or "")[:8], "pct": p,
                         "line": c.get("line") or "",
                         "ids": c.get("ids") or []} for c, p in zip(camps, pcts)]

            levels, ok = [], True
            for idx, ((tag, name, gives), lv) in enumerate(zip(LEVEL_META, data.get("levels") or [])):
                h = (lv.get("headline") or "").strip()
                if bad_headline(h, pid):
                    print("    ! headline 不合格，跳过该目的：", h)
                    ok = False
                    break
                item = {"tag": tag, "name": name, "gives": gives, "headline": h,
                        "points": [p for p in (lv.get("points") or []) if p]}
                if lv.get("note"):
                    item["note"] = lv["note"]
                if idx == 2:
                    item["camps"] = camp_out
                levels.append(item)

            if not ok or len(levels) < 3:
                continue

            purposes.append({
                "id": pid, "label": label, "hint": hint,
                "lead": data.get("lead") or "",
                "band": data.get("band") or {"source": "%d 条回答" % used,
                                             "split": "", "origin": "整篇回答可点开核对"},
                "levels": levels,
                "weighting": "vote_log",
            })
            time.sleep(1.2)

        if purposes:
            out.append({
                "id": topic["id"],
                "question": topic["question"],
                "meta": "%d 条真实回答 · 引用 %d 条（%d 位署名答主%s） · 数据来自知乎开放平台" % (
                    len(topic["answers"]), used, named,
                    (" + %d 条匿名" % anon) if anon else ""),
                "purposes": purposes,
            })

    path = ROOT.parent / "data.generated.js"

    merged = {}
    if path.exists():
        try:
            old = path.read_text(encoding="utf-8")
            arr = json.loads(old[old.find("["):old.rfind("]") + 1])
            merged = {t["id"]: t for t in arr}
        except Exception:
            merged = {}
    for t in out:
        merged[t["id"]] = t

    ordered = [merged[t["id"]] for t in raw if t["id"] in merged]

    path.write_text("window.TOPICS = " + json.dumps(ordered, ensure_ascii=False, indent=1) + ";\n",
                    encoding="utf-8")
    print("\n写出 %s，%d 个话题 / %d 个目的 / %d 张卡片" % (
        path, len(ordered), sum(len(t["purposes"]) for t in ordered),
        sum(len(p["levels"]) for t in ordered for p in t["purposes"])))


if __name__ == "__main__":
    main()
