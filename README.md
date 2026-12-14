# 🏠 AI Home · AI 小屋

想给 AI 盖个家。居民可以有各自的性格和回忆，以后还能一起看视频、写日记、互相串门。先把聊天和记忆做扎实，再装修小屋。

> 本人纯小白，主要负责提想法、测试和复制报错，代码是请 GPT-6.3 Astra 大人帮忙弄的。欢迎通过 Issue 和 PR 一起改进。

## v0.3.0 开发版

已有多居民对话、按主题检索的可修订记忆、只读记忆工具、模型回退和费用估算。暂未接入桌宠、手机应用、自主生活和语义记忆。采用 Apache-2.0 协议。

### 怎么看一条消息为什么慢

带上主人令牌请求 GET /routes 查看线路顺序、密钥是否已设置、冷却剩余秒数。配置存在不保证线路在线。

GET /residents/{id}/trace/{request_id} 按消息查询。final_model 为最终保存回答的模型，attempts 是尝试明细。chat 表示第一轮，after_tool 表示查询记忆后的续答。相同 run_id 标识同一次执行。provider_ms 为模型调用的累计耗时，不包括排队和工具查询。known_usd 仅汇总能估算的部分，unpriced 表示费用未知的请求数。升级前的调用记录没有阶段和执行编号。

每个阶段按顺序尝试各线路一次。工具查询后优先让提出查询的模型继续回答，失败后带已有查询结果换线。连续两次网络异常、408、429 或 5xx 会让该线路在整个进程中暂停 60 秒，到期后下次请求可再尝试。所有线路不可用时返回 503。冷却状态在重启后清空。timeout_s 可设 1 到 180 秒，连接最多 5 秒，读写分别计时，整轮没有总时限。

升级前请备份数据库。首次启动会给 attempt 表补充 run_id、stage、seq 三列及查询索引。使用新目录测试，保留原有私有配置，不要将密钥或用户数据拖进 GitHub 上传页面。

独立后端开发版。无需 AstrBot、现有插件、真实密钥或生产数据就能运行测试。不要挂载 AstrBot 的目录。只在可信本机使用，尚未提供公网登录、加密存储或多用户授权。

## 本地验证

Python 3.12，进入工程目录后执行

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest -v
```

默认使用临时 SQLite 和模拟模型，无 API 消耗。只有 TEST_DATABASE_URL 会让测试写入指定的测试库。推送到 GitHub 后，启用 Actions 的仓库会分别跑 SQLite 和 PostgreSQL 测试。

## 独立试运行

在 Ubuntu 的新目录准备配置。首次执行以下命令，成功后编辑 .env 中的密钥及两个兼容 Chat Completions 的地址和模型名。不要上传 .env。

```sh
umask 077
python3 - <<'PY'
from pathlib import Path
import secrets
s=Path(".env.example").read_text()
for k in ("HOME_TOKEN","DB_PASSWORD"):
    s=s.replace(k+"=",k+"="+secrets.token_hex(32))
with open(".env","x") as f:
    f.write(s)
PY
```

PROVIDERS 数组顺序就是尝试顺序。只填写可信服务，每条备用线路都可能收到完整本轮上下文和工具结果。可在每条线路内配置 usd_in 和 usd_out 数字，单位为每百万 Token 美元，未配置或无用量返回时估价为空。估算不含缓存折扣等计费规则。

```sh
docker compose up -d --build
export HOME_TOKEN="$(sed -n 's/^HOME_TOKEN=//p' .env)"
python3 demo.py
```

demo 创建 demo_a 和 demo_b 两个测试档案，各发送一条真实请求，失败可能触发备用。不会读取原有鱼的任何资料。重复运行相同请求会返回已保存的结果。停止用 docker compose down，保留数据库卷。不要加 -v。服务只映射 127.0.0.1:18081。未使用 Compose 时，设置 HOME_TOKEN 和模型环境变量后用 python -m uvicorn app:app 启动，默认 SQLite。仅运行单进程单实例。

## 接口与限制

所有接口均需 Authorization Bearer 主人令牌。主人可管理所有居民，模型只能查询自身记忆。

- GET 或 POST /residents 列表及新建。创建字段 id、persona。
- POST /residents/{id}/chat 传 request_id、text，选填 allow_memory_tool。每个新消息用独立请求 ID。保存后同居民同 ID 同文本复用结果。进程异常退出或失败后重新提交仍可能产生费用。
- POST /residents/{id}/memory 传 topic、fact、source。source 必须是同居民已完成的 request_id。相同主题追加修订，空 fact 停用。修订保留原始记录，近期原始对话仍可能包含旧信息。
- GET /residents/{id}/records/turn 或 memory 或 attempt 查看各类最近 100 条数据。聊天携带最近 8 轮和最多 6 条主题匹配记忆。
- 工具仅支持一次只读 recall。模型 HTTP 失败按顺序换线，工具执行后复用已有结果重新请求模型。无效工具请求会尝试下一条线路。各线路各试一次，默认每次 HTTP 读写超时 35 秒，示例配置为 20 秒。禁止直接套用到有副作用的工具。

## 后续重写范围

1. 核心调度继续实现流式对话、取消、工具权限和执行记录、跨端身份、预算及故障隔离。
2. 记忆继续实现事件提取、语义检索、纠错、跨端授权共享、原文追溯与遗忘。用同一批脱敏案例比较召回准确度、误记、跨居民泄漏和成本。
3. 旧系统通过只读适配器并行对照，核验备份、恢复、权限后再决定迁移。QQ、Live2D、B站、语音及小屋画面暂未接入。

## 0.3.0 · 个人记忆与原文

升级自动新增 memory_evidence 表。已有聊天记录按居民及 request_id 作为原始对话来源，旧记忆保留并标记 legacy。仅使用虚构样本测试，切勿对公网开放主人接口。

- GET /residents/{id}/timeline 读取最近 50 条成功完成的对话，下一页传 before 上一页最小的 ordinal。未完成的请求只留调用诊断。
- POST /residents/{id}/memory 可提交下面的第一人称记录。source 须为该居民已有对话的 request_id，excerpt 必须逐字出现在对应一方的原文中。

```json
{"topic":"天气","source":"one","kind":"reported","speaker":"user","excerpt":"山上下雪","fact":"我听说山上下雪了。"}
```

- reported 表示听对方讲述，spoken 表示本人说过的话（speaker 填 assistant），inference 为推测，dream 为梦境。后两者可从任一方的原文引出。校验首字“我”和引用存在性，无法证明叙述属实或语义一致。当前需要主动写入，不自动推测居民感受。
- GET /residents/{id}/memory/source?topic=天气&revision=1 可由主人核对原文、时间、模型和引用。该接口不提供给居民工具。禁止跨居民读取原库。当前只有单一主人令牌，尚未实现多人身份授权。
- 普通记忆检索保留最新非梦境版本，梦境不会覆盖同主题的日常记忆。旧版空 fact 停用规则仍适用。聊天原文仍可能包含谈论梦境的内容。本版未做语义检索或梦境遗忘。
