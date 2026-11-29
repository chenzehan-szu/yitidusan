#!/usr/bin/env python3
"""一题三读 · 本地服务

托管静态页面，并提供 /api/ask：按用户提问取知乎真实回答，再用直答生成三档读法。

启动：
    export ZHIHU_ACCESS_SECRET=你的密钥
    python3 server.py            # 默认 http://127.0.0.1:8000

密钥只从环境变量读取，不写文件、不返回给前端。
"""

import hashlib
import json
import signal
import math
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent
SEARCH_API = "https://developer.zhihu.com/api/v1/content/zhihu_search"
CHAT_API = "https://developer.zhihu.com/v1/chat/completions"
MODEL = "zhida-thinking-1p5"
CACHE_TTL = 3600
CACHE = {}
CACHE_LIMIT = 50


def cache_put(key, topic, sources):
    """写入话题缓存；超过上限按最旧淘汰，两条生成路径共用。"""
    CACHE[key] = (time.time(), topic, sources)
    while len(CACHE) > CACHE_LIMIT:
        oldest = min(CACHE, key=lambda k: CACHE[k][0])
        CACHE.pop(oldest, None)

LEVEL_META = [
    ("01", "所以呢", "一句话的答案，连同它成立的条件"),
    ("02", "怎么推的", "这个结论是怎么推出来的，什么时候会不成立"),
    ("03", "谁不同意", "三派各占多少，反方到底在反对什么"),
]

# 读法的 id→(label, hint) 由服务端定死，不采信模型回填，避免抄示例文案导致按钮与提示语错位。
LABELS = {
    "decide": ("该不该", "我还没拿定主意"),
    "understand": ("为什么", "我想弄明白在争什么"),
    "act": ("怎么做", "我已经决定了，从哪开始"),
}

PROMPT = """你在为一个叫「一题三读」的产品整理内容：把同一个问题下的真实知乎回答，拆成 2–3 种读法，每种读法都按三个深度写。

问题：{question}

以下是真实回答，格式为 [编号] 赞数 | 正文节选：
{answers}

请完成两件事。

一、从下面三个读法里，挑出这个问题真正适用的 2–3 个（不适用的不要硬凑）：
- 该不该（id=decide，读者还没拿定主意）
- 为什么（id=understand，读者想弄明白在争什么）
- 怎么做（id=act，读者已经决定，想知道从哪开始）

二、每个读法按三个深度写：
- 第一层 headline 是一句有判断的结论（不超过 45 字），points 两条——一条生活类比，一条反常识点。
- 第二层 headline 说清这个结论靠什么推出来（不超过 30 字），points 两到三条能判断对错的推理，note 写结论成立的前提。
- 第三层 headline 指出三派在哪一点上互不认同（不超过 35 字），points 一条，说清反对的人到底在反对什么。

三、把回答按立场归成 3 个阵营：名称不超过 6 字、一句话主张不超过 24 字、ids 是回答编号列表。每条回答只能归入一个阵营，三派都要有回答。

四、每个读法给一个 lead（回应读者目的的一句话，不超过 30 字）、band.source（这些回答的权威等级概况，不超过 22 字）、band.split（三派最关键的分歧点，不超过 20 字）。band.origin 固定写「整篇回答可点开核对」。

只输出 JSON，不要解释：
{{"purposes":[{{"id":"decide","label":"该不该","hint":"我还没拿定主意","lead":"...","band":{{"source":"...","split":"...","origin":"整篇回答可点开核对"}},"camps":[{{"name":"...","line":"...","ids":["A1","A2"]}}],"levels":[{{"headline":"...","points":["...","..."]}},{{"headline":"...","points":["...","..."],"note":"..."}},{{"headline":"...","points":["..."]}}]}}]}}
"""


def secret():
    s = os.environ.get("ZHIHU_ACCESS_SECRET", "").strip()
    if not s:
        return ""
    return s


def http_json(url, secret_value, payload=None, timeout=180):
    body = None
    headers = {
        "Authorization": "Bearer " + secret_value,
        "X-Request-Timestamp": str(int(time.time())),
        "Content-Type": "application/json",
    }
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def search(secret_value, query, count=10):
    params = urllib.parse.urlencode({"Query": query, "Count": min(count, 10)})
    return http_json(SEARCH_API + "?" + params, secret_value, None, timeout=25)


def gather_answers(secret_value, question, limit=18):
    """按问题取真实回答，去重后按赞数取前 limit 条。"""
    seen = {}
    last_error = ""
    queries = [question, question.rstrip("？?") + " 经验", question.rstrip("？?") + " 建议"]
    for q in queries:
        try:
            resp = search(secret_value, q)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise ApiError("auth", "密钥无效或已过期（HTTP %d）" % e.code)
            if e.code == 429:
                raise ApiError("quota", "搜索调用过于频繁或额度已用尽（HTTP 429）")
            continue
        except Exception:
            continue
        code = resp.get("Code")
        if code not in (0, None):
            msg = resp.get("Message") or ""
            low = msg.lower()
            if code == 20001 or "authorization" in low or "token" in low:
                raise ApiError("auth", "密钥无效或已过期（%s）" % msg)
            if "limit" in low or "quota" in low or "exceed" in low:
                raise ApiError("quota", "搜索额度已用尽（%s）" % msg)
            last_error = "搜索接口返回 %s：%s" % (code, msg)
            continue
        for it in ((resp.get("Data") or {}).get("Items") or []):
            cid = it.get("ContentID")
            text = (it.get("ContentText") or "").strip()
            if not cid or cid in seen or len(text) < 150:
                continue
            seen[cid] = {
                "id": cid,
                "query": q,
                "type": it.get("ContentType"),
                "title": (it.get("Title") or "").strip(),
                "text": text,
                "url": it.get("Url"),
                "author": it.get("AuthorName") or "",
                "authority": it.get("AuthorityLevel"),
                "vote": it.get("VoteUpCount") or 0,
                "comment": it.get("CommentCount") or 0,
            }
        time.sleep(0.4)
    answers = sorted(seen.values(), key=lambda x: (-int(x.get("vote") or 0), -int(x.get("authority") or 0)))
    return answers[:limit]


def build_block(answers, cut=300):
    lines = []
    for n, a in enumerate(answers, 1):
        text = re.sub(r"\s+", " ", a["text"])[:cut]
        lines.append("[A%d] 赞%s | %s" % (n, int(a.get("vote") or 0), text))
    return "\n".join(lines)


def parse_json(text):
    t = re.sub(r"^```(?:json)?|```$", "", (text or "").strip(), flags=re.M).strip()
    i, j = t.find("{"), t.rfind("}")
    if i < 0 or j < 0:
        raise ValueError("模型没有返回 JSON")
    return json.loads(t[i:j + 1])


def weights_to_pct(weights):
    total = sum(weights)
    if total <= 0:
        return [0] * len(weights)
    raw = [w / total * 100 for w in weights]
    pct = [int(math.floor(x)) for x in raw]
    for i in sorted(range(len(raw)), key=lambda k: raw[k] - pct[k], reverse=True)[:100 - sum(pct)]:
        pct[i] += 1
    return pct


class ApiError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# 公网部署的额度保护：直答免费额度 100 次/日，默认留 60 次余量给缓存未命中的真实访客。
# 调大或设为 0 可关闭保护（例如做额度实验前）。
try:
    DAILY_LIMIT = int(os.environ.get("DAILY_GEN_LIMIT", "40"))
except ValueError:
    DAILY_LIMIT = 40
QUOTA = {"day": "", "count": 0}


def quota_state():
    """返回 (今日已用次数, 上限)；跨天自动归零，上限 <= 0 表示不限制。"""
    today = time.strftime("%Y-%m-%d")
    if QUOTA["day"] != today:
        QUOTA["day"] = today
        QUOTA["count"] = 0
    return QUOTA["count"], DAILY_LIMIT


def quota_guard():
    used, limit = quota_state()
    if limit > 0 and used >= limit:
        raise ApiError("quota", "今日实时生成次数已用完，精选话题不受影响")


def quota_charge():
    quota_state()  # 先初始化当日日期，否则服务启动首日的计数会被下一次 quota_state 的跨天重置清零
    QUOTA["count"] += 1


def generate_from(secret_value, question, answers):
    """调直答生成三档。平台对较长输入会返回固定兜底文案（100% 复现、<1s、finish=stop），
    检测到后自动缩小样本（减少条数、截短正文）逐级重试，并把生效参数打到日志用于观察阈值。"""
    last = None
    data = None
    plans = [(300, len(answers)), (160, min(len(answers), 12)), (90, min(len(answers), 8))]
    for cut, n in plans:
        payload = {
            "model": MODEL,
            "stream": False,
            "messages": [{"role": "user", "content": PROMPT.format(
                question=question, answers=build_block(answers[:n], cut=cut))}],
        }
        try:
            resp = http_json(CHAT_API, secret_value, payload)
            raw = (resp.get("choices") or [{}])[0].get("message", {}).get("content") or ""
            if raw.strip().startswith("我会回答"):
                last = "平台返回兜底文案（疑似输入过长或触发风控）"
                print("[gen] 命中兜底文案，缩小样本重试 cut=%d n=%d" % (cut, n))
                continue
            data = parse_json(raw)
            if data.get("purposes"):
                print("[gen] 成功 cut=%d n=%d prompt=%d字" % (
                    cut, n, len(PROMPT.format(question=question, answers=build_block(answers[:n], cut=cut)))))
                break
            last = "模型返回内容为空"
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise ApiError("auth", "密钥无效或已过期（HTTP %d）" % e.code)
            if e.code == 429:
                raise ApiError("quota", "直答额度已用尽，请稍后再试（HTTP 429）")
            last = "直答接口返回 HTTP %d" % e.code
        except Exception as e:
            last = str(e)
    if not (data and data.get("purposes")):
        raise ApiError("gen_failed", last or "生成失败")

    votes = [int(a.get("vote") or 0) for a in answers]
    purposes = []
    for p in (data.get("purposes") or [])[:3]:
        pid = p.get("id")
        if pid not in LABELS:
            continue
        camps = [c for c in (p.get("camps") or []) if c.get("ids")][:3]
        levels_in = p.get("levels") or []
        if len(camps) != 3 or len(levels_in) < 3:
            continue
        weights = [0.0, 0.0, 0.0]
        for i, c in enumerate(camps):
            for aid in c.get("ids") or []:
                n = int(re.sub(r"\D", "", str(aid)) or 0)
                if 0 < n <= len(votes):
                    weights[i] += math.log10(1 + votes[n - 1])
        pcts = weights_to_pct(weights)

        levels = []
        for idx, ((tag, name, gives), lv) in enumerate(zip(LEVEL_META, levels_in)):
            item = {
                "tag": tag,
                "name": name,
                "gives": gives,
                "headline": (lv.get("headline") or "").strip(),
                "points": [x for x in (lv.get("points") or []) if x],
            }
            if not item["headline"] or not item["points"]:
                levels = []
                break
            if lv.get("note"):
                item["note"] = lv["note"]
            if idx == 2:
                item["camps"] = [
                    {"name": c.get("name") or "", "line": c.get("line") or "",
                     "pct": pcts[i], "ids": c.get("ids") or []}
                    for i, c in enumerate(camps)
                ]
            levels.append(item)
        if len(levels) < 3:
            continue

        purposes.append({
            "id": pid,
            "label": LABELS[pid][0],
            "hint": LABELS[pid][1],
            "lead": p.get("lead") or "",
            "band": p.get("band") or {"source": "引用 %d 条回答" % len(answers),
                                      "split": "", "origin": "整篇回答可点开核对"},
            "levels": levels,
            "weighting": "vote_log",
        })

    if not purposes:
        raise ApiError("gen_failed", "生成结果不完整，换一个问题再试")

    authors = [a.get("author") for a in answers if a.get("author")]
    meta = "引用 %d 条真实回答（%d 位署名答主） · 实时取自知乎开放平台" % (
        len(answers), len(set(authors)))
    topic = {
        "id": "live-" + hashlib.sha1(question.encode("utf-8")).hexdigest()[:10],
        "question": question,
        "meta": meta,
        "purposes": purposes,
        "live": True,
        "generatedAt": int(time.time()),
    }
    sources = {
        "total": len(answers),
        "items": [
            {"author": a.get("author") or "", "vote": int(a.get("vote") or 0),
             "title": (a.get("title") or "").replace(" - 知乎", ""),
             "type": a.get("type") or "Answer", "url": a.get("url") or ""}
            for a in answers
        ],
    }
    return topic, sources


def gen_topic(secret_value, question):
    answers = gather_answers(secret_value, question)
    if len(answers) < 6:
        raise ApiError("no_data", "这个问题下没取到足够的真实回答，换个问法试试")
    return generate_from(secret_value, question, answers)


SEARCH_TTL = 600
SEARCH_CACHE = {}


def search_phase(secret_value, question):
    answers = gather_answers(secret_value, question)
    if len(answers) < 6:
        raise ApiError("no_data", "这个问题下没取到足够的真实回答，换个问法试试")
    token = hashlib.sha1((question + str(time.time())).encode("utf-8")).hexdigest()[:16]
    now = time.time()
    for k in [k for k, v in SEARCH_CACHE.items() if now - v[0] > SEARCH_TTL]:
        SEARCH_CACHE.pop(k, None)
    SEARCH_CACHE[token] = (now, question, answers)
    if len(SEARCH_CACHE) > 30:
        oldest = min(SEARCH_CACHE, key=lambda k: SEARCH_CACHE[k][0])
        SEARCH_CACHE.pop(oldest, None)
    authors = len({a.get("author") for a in answers if a.get("author")})
    return {"token": token, "count": len(answers), "authors": authors, "question": question}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self):
        if urllib.parse.urlparse(self.path).path == "/health":
            self.send_json(200, {
                "ok": True,
                "service": "yitidusan",
                "secret_configured": bool(secret()),
                "cached": len(CACHE),
                "daily_used": quota_state()[0],
                "daily_limit": DAILY_LIMIT,
            })
            return
        if urllib.parse.urlparse(self.path).path == "/api/ask":
            self.send_json(405, {"ok": False, "code": "method_not_allowed", "message": "请使用 POST"})
            return
        super().do_GET()

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if path not in ("/api/ask", "/api/search", "/api/generate"):
            self.send_json(404, {"ok": False, "code": "not_found", "message": "接口不存在"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception:
            self.send_json(400, {"ok": False, "code": "bad_request", "message": "请求格式不对"})
            return

        if path == "/api/search":
            self.handle_search(data)
            return
        if path == "/api/generate":
            self.handle_generate(data)
            return

        question = (data.get("question") or "").strip()
        if len(question) < 2 or len(question) > 60:
            self.send_json(400, {"ok": False, "code": "bad_question", "message": "问题请控制在 2–60 字"})
            return

        key = hashlib.sha1(question.encode("utf-8")).hexdigest()
        hit = CACHE.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL:
            self.send_json(200, {"ok": True, "cached": True, "topic": hit[1], "sources": hit[2]})
            return

        if not secret():
            self.send_json(503, {"ok": False, "code": "no_secret",
                                 "message": "服务端未配置 ZHIHU_ACCESS_SECRET"})
            return

        started = time.time()
        try:
            quota_guard()
            topic, sources = gen_topic(secret(), question)
        except ApiError as e:
            self.send_json(503 if e.code in ("auth", "no_secret") else 429 if e.code == "quota" else 502,
                           {"ok": False, "code": e.code, "message": e.message})
            return
        except urllib.error.URLError as e:
            self.send_json(504, {"ok": False, "code": "network", "message": "连不上知乎接口：%s" % e.reason})
            return
        except Exception as e:
            self.send_json(500, {"ok": False, "code": "server_error", "message": str(e)[:200]})
            return

        cache_put(key, topic, sources)
        quota_charge()
        self.send_json(200, {"ok": True, "cached": False, "elapsed": round(time.time() - started, 1),
                             "topic": topic, "sources": sources})

    def handle_search(self, data):
        question = (data.get("question") or "").strip()
        if len(question) < 2 or len(question) > 60:
            self.send_json(400, {"ok": False, "code": "bad_question", "message": "问题请控制在 2–60 字"})
            return
        if not secret():
            self.send_json(503, {"ok": False, "code": "no_secret", "message": "服务端未配置 ZHIHU_ACCESS_SECRET"})
            return
        try:
            quota_guard()
            info = search_phase(secret(), question)
        except ApiError as e:
            self.send_json(503 if e.code in ("auth", "no_secret") else 429 if e.code == "quota" else 502,
                           {"ok": False, "code": e.code, "message": e.message})
            return
        except Exception as e:
            self.send_json(502, {"ok": False, "code": "search_failed", "message": str(e)[:200]})
            return
        self.send_json(200, dict(info, ok=True))

    def handle_generate(self, data):
        token = (data.get("token") or "").strip()
        hit = SEARCH_CACHE.get(token)
        if not hit or time.time() - hit[0] > SEARCH_TTL:
            self.send_json(410, {"ok": False, "code": "expired",
                                 "message": "这一步的取数结果已过期，请重新提问"})
            return
        _, question, answers = hit
        started = time.time()
        try:
            quota_guard()
            topic, sources = generate_from(secret(), question, answers)
        except ApiError as e:
            self.send_json(503 if e.code in ("auth", "no_secret") else 429 if e.code == "quota" else 502,
                           {"ok": False, "code": e.code, "message": e.message})
            return
        except Exception as e:
            self.send_json(500, {"ok": False, "code": "server_error", "message": str(e)[:200]})
            return
        cache_put(hashlib.sha1(question.encode("utf-8")).hexdigest(), topic, sources)
        quota_charge()
        self.send_json(200, {"ok": True, "cached": False, "elapsed": round(time.time() - started, 1),
                             "topic": topic, "sources": sources})

    def send_json(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # 生成要 30–60 秒，用户等不及关掉页面属正常情况，不必在日志里留堆栈
            self.close_connection = True


def main():
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    if not secret():
        print("提示：未设置 ZHIHU_ACCESS_SECRET，实时提问会返回提示；精选话题仍可正常浏览。")
    srv = ThreadingHTTPServer((host, port), Handler)
    print("已启动：http://%s:%d（端口来自 PORT，监听地址来自 HOST）" % (host, port))

    def stop(signum, frame):
        raise KeyboardInterrupt
    try:
        signal.signal(signal.SIGTERM, stop)
    except Exception:
        pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
        srv.server_close()


if __name__ == "__main__":
    main()