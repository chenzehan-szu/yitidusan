#!/usr/bin/env python3
"""交付前自检：数量、占比口径、标题格式、出处、页面无障碍要点。"""

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from server import LABELS  # noqa: E402  读法与 label/hint 的唯一来源
NON_VERB_HEAD = ("先", "如果", "你", "要", "三", "这", "那", "既然", "已经", "但", "而", "对")
problems = []


def load_js(path):
    s = path.read_text(encoding="utf-8")
    return json.loads(s[s.find("["):s.rfind("]") + 1])


def check(cond, msg):
    if not cond:
        problems.append(msg)


def luminance(hex_color):
    h = hex_color.lstrip("#")
    rgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(rgb[0]) + 0.7152 * f(rgb[1]) + 0.0722 * f(rgb[2])


def contrast(a, b):
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return round((hi + 0.05) / (lo + 0.05), 2)


topics = load_js(ROOT / "data.generated.js")
sources = json.loads((ROOT / "sources.js").read_text(encoding="utf-8").split("=", 1)[1].strip().rstrip(";"))
html = (ROOT / "index.html").read_text(encoding="utf-8")

check(len(topics) == 3, "话题数不是 3")
check(sum(len(t["purposes"]) for t in topics) == 9, "用途数不是 9")
check(sum(len(p["levels"]) for t in topics for p in t["purposes"]) == 27, "卡片数不是 27")

for t in topics:
    items = sources.get(t["id"], {}).get("items", [])
    check(len(items) == 18, "%s 出处条数不是 18" % t["id"])
    check(all(i["url"].startswith("https://") for i in items), "%s 存在非 https 链接" % t["id"])
    named = len({i["author"] for i in items if i["author"]})
    anon = sum(1 for i in items if not i["author"])
    if anon:
        ok = ("%d 位署名答主 + %d 条匿名" % (named, anon)) in t["meta"]
    else:
        ok = ("%d 位答主" % named) in t["meta"]
    check(ok, "%s meta 答主数与出处不一致：%s" % (t["id"], t["meta"]))

    for p in t["purposes"]:
        camps = p["levels"][2].get("camps") or []
        check(len(camps) == 3, "%s/%s 阵营数不是 3" % (t["id"], p["id"]))
        check(sum(c["pct"] for c in camps) == 100, "%s/%s 占比合计不是 100" % (t["id"], p["id"]))
        check(p.get("weighting") == "vote_log", "%s/%s 缺少加权标记" % (t["id"], p["id"]))
        check(LABELS.get(p["id"]) == (p["label"], p.get("hint", "")),
              "%s/%s 的 label/hint 与 id 映射不一致：%s / %s" % (
                  t["id"], p["id"], p["label"], p.get("hint", "")))
        check(p["band"].get("origin") == "整篇回答可点开核对", "%s/%s 出处文案不符" % (t["id"], p["id"]))
        check("位答主" not in p["band"].get("source", ""),
              "%s/%s band.source 仍写死答主数：%s" % (t["id"], p["id"], p["band"].get("source")))
        if p["id"] == "act":
            for i, lv in enumerate(p["levels"]):
                check(not lv["headline"].startswith(NON_VERB_HEAD),
                      "%s act L%d 标题不是动词开头：%s" % (t["id"], i + 1, lv["headline"]))

check("每句话可点回原文段落" not in html, "页面仍残留逐句引用文案")
check("data.generated.js" in html and "sources.js" in html, "页面未引用数据脚本")
check('id="card" aria-live' not in html, "整卡仍挂 aria-live")
check('id="status" role="status" aria-live="polite"' in html, "缺少状态播报区")
check(html.count('class="src"') <= 2, "出处容器可能存在重复渲染")
check("queryString" in html and 'q.set("t"' in html, "分享链接未使用查询参数")
check('t ? t.id' in html, "分享链接未使用话题标识")

faint = re.search(r"--faint:(#[0-9A-Fa-f]{6})", html)
bg = re.search(r"--bg:(#[0-9A-Fa-f]{6})", html)
if faint and bg:
    ratio = contrast(faint.group(1), bg.group(1))
    check(ratio >= 4.5, "辅助文字对比度 %.2f 低于 4.5" % ratio)
    print("对比度 --faint/--bg = %.2f" % ratio)

no_ids = [ "%s/%s" % (t["id"], p["id"]) for t in topics for p in t["purposes"]
           if p["id"] == "act" or True if not all(c.get("ids") for c in p["levels"][2].get("camps", [])) ]
if no_ids:
    print("提示：%d 个用途的阵营缺少 ids，占比无法从回答编号独立复算" % len(no_ids))
check((ROOT / "server.py").exists(), "缺少 server.py")
check('id="askInput"' in html and ("/api/ask" in html or ("/api/search" in html and "/api/generate" in html)),
      "页面未接入实时提问")
check("/api/search" in html and "/api/generate" in html, "页面未使用两阶段接口")
check("ZHIHU_ACCESS_SECRET" not in html
      and "ZHIHU_ACCESS_SECRET" not in (ROOT / "data.generated.js").read_text(encoding="utf-8")
      and "ZHIHU_ACCESS_SECRET" not in (ROOT / "sources.js").read_text(encoding="utf-8"),
      "前端文件出现密钥变量名")
check(not (ROOT / ".env").exists(), "交付目录存在 .env")
check((ROOT / "README.md").exists(), "缺少启动说明")
print("检查完成，问题 %d 条" % len(problems))
for p in problems:
    print(" -", p)
sys.exit(1 if problems else 0)
