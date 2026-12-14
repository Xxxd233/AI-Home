# 🏠 AI Home · AI 小屋

想给 AI 盖个家。居民可以有各自的性格和回忆，以后还能一起看视频、写日记、互相串门。先把聊天和记忆做扎实，再装修小屋。

> 本人纯小白，主要负责提想法、测试和复制报错，代码是请 GPT-6.3 Astra 大人帮忙弄的。欢迎通过 Issue 和 PR 一起改进。

## v0.3.3 开发版

已有多居民对话、按主题检索的可修订记忆、只读记忆工具、模型回退和费用估算。暂未接入桌宠、手机应用、自主生活和语义记忆。采用 Apache-2.0 协议。

### 关系怎么变化

目前只记录每位居民自己对屋主的看法，不读取旧聊天，不推断屋主是否喜欢居民。房间之间的互动留待多方身份接入。沿用自动记忆开关，关闭时不写关系记录。已保存的状态仍会作为聊天参考。所有变化和成功对话在同一事务提交。

- 普通聊天只增加熟悉度。按 HOME_TIMEZONE 划分日期，同日相同内容忽略大小写、标点和空格后只计一次，每天最多 3 点。至少两天、4 点进入「熟悉」。换一种说法可能被算作新内容。
- 只有可信的屋主端可以随聊天附带 relationship_event。不要把模型生成的字段直接转发。kept 增加信任，broken 降低信任并登记分歧，cooperate 增加默契，disagree 只登记分歧。repair 通过 resolves 指向未解决事件，仅关闭该分歧。每次变化按 importance（1 至 3）乘 confidence（大于 0 且不超过 1）计算，信任每天累计绝对变化最多 4 点，默契最多 3 点。相同事件 ID 重复提交返回 409，原请求原样重试复用结果。线路故障不算失约。
- 熟悉后，信任至少 3、默契至少 2、最近连续两次信任变化为正且没有待解分歧，履约、合作或修复可以进入「默契逐渐形成」。连续两次信任下降且降到 1 或以下才回到熟悉。离线只更新近期活跃状态。阶段或有无分歧发生改变才更新第一人称摘要。数值是待校准的内部规则。
- 「别再提了」「我累了」当轮就提示模型收住，成功后保持暂停提示，直到「可以继续聊了」。目前只识别部分完整短句，提示不能保证模型一定遵守。暂停不扣信任。

示例请求发往 `POST /residents/{id}/chat`，其中事件描述屋主履行了一次约定。

```json
{"request_id":"demo1","text":"我按约把书带来了。","relationship_event":{"id":"book1","kind":"kept","importance":2,"confidence":1}}
```

带主人令牌请求 `GET /residents/{id}/relationship` 查看当前状态，追加 `/history` 查看最近 50 条变化、算法版本和对话编号。下一页用 `?before=上一页最小序号`。明细仅供后台核查，聊天模型只收到文字摘要或边界提示。

### 自动记忆怎么工作

默认开启。聊天成功后，本地规则只检查这一轮用户的短句，不扫描旧记录，不额外调用模型。支持「叫我小蓝」「我最喜欢喝红茶」「我最喜欢的颜色是蓝色」「测试暗号是蓝莓」「我不再喜欢下雨」。居民以第一人称记录听到的内容，并保留原话出处。复杂语句可能漏记或误判，请勿发送真实密码。

同一居民同主题的最新自动记录如果内容相同，只留去重回执。内容改变则新增版本，仍可查第一次的记录。人工修改或撤回的主题受保护。普通检索中旧记录逐渐降权，重要程度越高影响越小。明确日期、首次查询和直接命中主题时保留原评分。不会因时间删除记录。

带主人令牌访问 `GET /residents/{id}/memory/formation/{request_id}` 可以查看新增 created、修订 revised、重复 duplicate、人工保护 protected、未生成 no_record。不存在的对话返回 404。

全局关闭可在 .env 设置 `AUTO_MEMORY=0` 并重建服务容器。单次关闭可在聊天请求里加 `"auto_memory": false`。关闭后仍保存聊天记录，仍会检索已有记忆。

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
2. 记忆继续实现事件提取、语义检索、纠错、同一居民跨端访问、原文追溯与遗忘。用同一批虚构案例比较召回准确度、误记、跨居民泄漏和成本。
3. 旧系统通过只读适配器并行对照，核验备份、恢复、权限后再决定迁移。QQ、Live2D、B站、语音及小屋画面暂未接入。

## 0.3.0 · 个人记忆与原文

升级自动新增 memory_evidence 表。已有聊天记录按居民及 request_id 作为原始对话来源，旧记忆保留并标记 legacy。仅使用虚构样本测试，切勿对公网开放主人接口。

- GET /residents/{id}/timeline 读取最近 50 条成功完成的对话，下一页传 before 上一页最小的 ordinal。未完成的请求只留调用诊断。
- POST /residents/{id}/memory 可提交下面的第一人称记录。source 须为该居民已有对话的 request_id，excerpt 必须逐字出现在对应一方的原文中。

```json
{"topic":"天气","source":"one","kind":"reported","speaker":"user","excerpt":"山上下雪","fact":"我听说山上下雪了。"}
```

- reported 表示听对方讲述，spoken 表示本人说过的话（speaker 填 assistant），inference 为推测，dream 为梦境。后两者可从任一方的原文引出。校验首字“我”和引用存在性，无法证明叙述属实或语义一致。推测、梦境和本人发言仍需主动写入。
- GET /residents/{id}/memory/source?topic=天气&revision=1 可由主人核对原文、时间、模型和引用。该接口不提供给居民工具。禁止跨居民读取原库。当前只有单一主人令牌，尚未实现多人身份授权。
- 普通记忆检索保留最新非梦境版本，梦境不会覆盖同主题的日常记忆。旧版空 fact 停用规则仍适用。聊天原文仍可能包含谈论梦境的内容。尚未接入向量模型或梦境遗忘。

## 0.3.1 · 检索与验证

新增 POST /residents/{id}/memory/search，沿用主人令牌。只查询，不调用模型。聊天会自动使用相同的检索器，启用只读工具时可以按另一关键词再查一次。返回 [] 表示没有符合条件且可放入预算的记录。召回结果不等于模型最终回答。

已有对话 one 中，对方说过“约好暗号是蓝风铃”。向 /residents/{id}/memory 写入一条带可选标签的记录：

```json
{"topic":"周末暗号","source":"one","kind":"reported","speaker":"user","excerpt":"暗号是蓝风铃","fact":"我听小甲说暗号是蓝风铃。","people":["小甲"],"aliases":["碰头信号"],"event_key":"weekend-01","importance":3}
```

搜索示例：

```json
{"text":"周末的口令","person":"小甲","related":true,"limit":6,"budget":2000}
```

- 每个主题是一条版本链。不同人物、不同事件若要独立保留，使用不同主题。每次写入需提供本次标签，不继承旧标签。标签由写入方给出，未自动提取。旧版数据无需重写。
- 先限定居民、剔除梦境与已停用历史，再按时间范围取每主题一条。同一来源用最新修订，跨来源按对话时间排序。支持今天、昨天、前天、上周、上个月、YYYY-MM-DD 和第一次/最早。一次只指定一个范围。时间指原对话完成时间，不代表叙述的事情真正发生时间。默认 Asia/Shanghai，可设置 HOME_TIMEZONE。只读工具沿用原问题的时间限制。
- 本地近义词表、手动别名、主题和中英文片段参与匹配。人物参数严格匹配 people 标签。importance 取 0 至 5，最多加 10 分，不会单独造成命中。推测降权。返回 reasons、score 和原文指针，分数不是概率。
- related 允许跟随前两条直接命中的非空事件编号，扩展一层同居民、同范围的记忆。每次最多 6 条、约 2000 个序列化字符，查询接口可以调整。此限制不含聊天历史，也不是 Token 数。
- 当前按居民扫描候选，无外部向量接口。未标注的人名、复杂改述、多日期提问可能误匹配。仅记忆候选受到时间和梦境过滤，最近对话另行输入模型。主人可查所有居民，居民工具没有跨库入口。

执行 python -m unittest -v，test_retrieval.py 含 10 个固定查询及时间、跨库、预算、工具续查等回归测试。全部使用虚构数据，不能据此推断长期真实对话准确率。
