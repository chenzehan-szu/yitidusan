#!/usr/bin/env python3
"""按赞数对数加权，重算各用途「谁不同意」的三派占比。

文本一律不动，只改 camps 的 pct，并写入 weighting 标记。
归并由直答完成：把已被引用的 18 条回答，重新分到该用途已有的三个阵营里。
"""

import json
import math
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import generate  # noqa: E402


def load_topics():
    path = ROOT.parent / "data.generated.js"
    s = path.read_text(encoding="utf-8")
    return path, json.loads(s[s.find("["):s.rfind("]") + 1])


def build_block(answers, limit=18, cut=260):
    picked = sorted(answers, key=lambda a: (-generate.num(a.get("vote")), -generate.num(a.get("authority"))))[:limit]
    lines, votes = [], []
    for n, a in enumerate(picked, 1):
        text = " ".join((a.get("text") or "").split())[:cut]
        lines.append("[A%d] 赞%s | %s" % (n, generate.num(a.get("vote")), text))
        votes.append(generate.num(a.get("vote")))
    return "\n".join(lines), votes


PROMPT = """你在核对一份立场归并结果。问题：{question}。读者目的：{label}。

下面这张表里已经有三派，请把每条回答分到其中一派。

三派：
{camps}

回答（共 {n} 条）：
{answers}

要求：
1. 每条回答必须且只能归入一派，编号不重不漏，共 {n} 条。
2. 只依据回答的实际主张判断，不要为了凑数硬塞；确实两边都不像的，归到最接近的一派。
3. 划分要从「{label}」这个目的出发：不同目的的阵营划分可以不同，不要套用其他目的的划分。
4. 只输出 JSON，不要解释：{{"assign":{{"A1":0,"A2":2,...}}}}，数字 0/1/2 对应上面三派的顺序。
"""


def weights_to_pct(weights):
    total = sum(weights)
    if total <= 0:
        return [0, 0, 0]
    raw = [w / total * 100 for w in weights]
    pct = [int(math.floor(x)) for x in raw]
    rem = 100 - sum(pct)
    order = sorted(range(len(raw)), key=lambda i: raw[i] - pct[i], reverse=True)
    for i in order[:rem]:
        pct[i] += 1
    return pct


def run():
    secret = generate.load_secret()
    path, topics = load_topics()
    raw = {t["id"]: t for t in json.loads((ROOT / "raw.json").read_text(encoding="utf-8"))}
    done = skipped = 0

    only = sys.argv[1] if len(sys.argv) > 1 else None
    for topic in topics:
        if only and topic["id"] != only:
            continue
        answers = raw[topic["id"]]["answers"]
        block, votes = build_block(answers)
        for purpose in topic["purposes"]:
            camps = purpose["levels"][2].get("camps") or []
            if len(camps) != 3:
                print("  ! %s/%s 阵营数不是 3，跳过" % (topic["id"], purpose["id"]))
                skipped += 1
                continue
            camp_lines = "\n".join("%d. %s —— %s" % (i, c["name"], c["line"]) for i, c in enumerate(camps))
            prompt = PROMPT.format(question=topic["question"], label=purpose["label"],
                                   camps=camp_lines, n=len(votes), answers=block)
            assign = None
            for attempt in range(2):
                try:
                    data = generate.ask_json(secret, prompt)
                    a = data.get("assign") or {}
                    if len(a) == len(votes) and all(("A%d" % (i + 1)) in a for i in range(len(votes))):
                        assign = [int(a["A%d" % (i + 1)]) for i in range(len(votes))]
                        if all(0 <= x <= 2 for x in assign) and len(set(assign)) == 3:
                            break
                    assign = None
                except Exception as e:
                    print("    ! 第%d次归并失败：%s" % (attempt + 1, e))
            if assign is None:
                print("  ! %s/%s 归并结果不合格，保留原占比" % (topic["id"], purpose["id"]))
                skipped += 1
                continue

            weights = [0.0, 0.0, 0.0]
            counts = [0, 0, 0]
            for c in camps:
                c["ids"] = []
                c["pct"] = 0
            for n, (camp_id, vote) in enumerate(zip(assign, votes), 1):
                weights[camp_id] += math.log10(1 + max(vote, 0))
                counts[camp_id] += 1
                camps[camp_id]["ids"].append("A%d" % n)
            pct = weights_to_pct(weights)
            for i, c in enumerate(camps):
                c["pct"] = pct[i]
            purpose["weighting"] = "vote_log"
            purpose["campCounts"] = counts
            done += 1
            print("  → %s/%s 归属条数 %s 加权占比 %s" % (topic["id"], purpose["id"], counts, pct))

    path.write_text("window.TOPICS = " + json.dumps(topics, ensure_ascii=False, indent=1) + ";\n", encoding="utf-8")
    print("完成 %d 个用途，跳过 %d 个" % (done, skipped))


if __name__ == "__main__":
    run()