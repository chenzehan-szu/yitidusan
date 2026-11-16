# 一题三读

同一个问题，三种读法：先给一句准话（所以呢），再给推断过程与失效条件（凭什么），最后给三派分歧与占比（谁不同意）。

知乎黑客松 S3 · 湾区共创季参赛原型，赛道：社区 × 知识发现。

## 两种用法

1. **精选话题**（离线可用）：内置 3 个话题、9 个用途、27 张卡片，直接打开页面就能看，数据来自知乎开放平台真实回答。
2. **实时提问**（需要本地服务）：输入任意问题，服务端现场取真实回答、调用直答生成三档，页面渲染结果。单次提问通常 20–60 秒。

## 启动

```bash
export ZHIHU_ACCESS_SECRET=你的知乎开放平台 Access Secret
python3 server.py
```

浏览器打开 http://127.0.0.1:8000

不设置密钥也能启动：页面照常浏览精选话题，实时提问会明确提示「服务端未配置密钥」。

端口可用 `PORT` 覆盖，例如 `PORT=8080 python3 server.py`。

## 实时提问链路

```
浏览器 ──POST /api/ask {question}──▶ server.py
                                     │ 1. 搜索接口取真实回答（3 个问法、去重、按赞排序，取 18 条）
                                     │ 2. 一次直答调用，生成 2–3 种读法 × 三档
                                     │ 3. 阵营占比按赞同数取对数加权，由条数算出
                                     ▼
                              返回 topic + sources（原文链接）
```

- 每次提问只消耗 **1 次直答调用**，搜索结果去重使用；同一问题 1 小时内走内存缓存。
- 页面按两段真实阶段提示进度：`POST /api/search` 取回答 → `POST /api/generate` 写三档，前端分别显示「已取到 N 条」与「正在写三档」。
- 所有生成内容的输入都是本次取回的真实回答，模型只做归纳；原文链接随结果返回，页面可逐条点开。
- 失败回退：未配置密钥、额度耗尽、接口超时、取不到足够回答时，接口返回明确错误码，页面保留精选话题并提示原因，不会白屏。

### 接口

`POST /api/search`（取回答，约 2–10 秒）

```json
{ "question": "要不要读博？" }
```

成功：`{ "ok": true, "token": "…", "count": 18, "authors": 15 }`；token 10 分钟内有效。

`POST /api/generate`（写三档，约 20–50 秒）

```json
{ "token": "…" }
```

成功：`{ "ok": true, "elapsed": 33.3, "topic": {...}, "sources": {...} }`

`POST /api/ask` 保留为一步式接口，内部依次执行上面两步，供脚本或旧调用使用。

失败：HTTP 400/429/502/503/504 + `{ "ok": false, "code": "quota|auth|no_secret|no_data|gen_failed|network", "message": "..." }`

## 目录

```
index.html            页面（精选话题 + 实时提问）
data.generated.js     精选话题数据
sources.js            精选话题的原文出处
server.py             本地服务：静态托管 + /api/ask
pipeline/fetch.py     抓取真实回答 → raw.json
pipeline/generate.py  调用直答生成三档 → data.generated.js
pipeline/reweight.py  重新归并阵营、按赞数对数加权重算占比
pipeline/check.py     交付前自检
pipeline/raw.json     语料
```

## 校验

```bash
python3 pipeline/check.py
```

检查数量（3 话题 / 9 用途 / 27 卡）、占比合计、加权标记、act 标题动词开头、出处去重与 https、页面对比度、无障碍播报、分享参数等。

## 已知限制

- 精选话题只有 3 个，实时链路才覆盖任意问题；实时链路依赖网络与额度。
- 缓存只在内存，重启即失效。
- 精选话题的阵营百分比缺少回答编号（ids），可按 `pipeline/reweight.py` 重新归并补齐；实时生成的卡片自带 ids。
- 未接入 OAuth，个性化仅基于本地深度偏好。
- 部署到公网时，密钥通过平台环境变量注入，不要写进仓库或前端。

## 安全

- 密钥只从 `ZHIHU_ACCESS_SECRET` 读取，不落盘、不返回给前端、不写日志。
- `.gitignore` 已忽略 `.env*`、数据备份与缓存文件。
