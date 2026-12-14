# AI 小屋 · Home Core 0.1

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

demo 创建 fish 和 dragon 两个测试档案，各发送一条真实请求，失败可能触发备用。不会读取原有鱼的任何资料。重复运行相同请求会返回已保存的结果。停止用 docker compose down，保留数据库卷。不要加 -v。服务只映射 127.0.0.1:18081。未使用 Compose 时，设置 HOME_TOKEN 和模型环境变量后用 python -m uvicorn app:app 启动，默认 SQLite。仅运行单进程单实例。

## 接口与限制

所有接口均需 Authorization Bearer 主人令牌。主人可管理所有居民，模型只能查询自身记忆。

- GET 或 POST /residents 列表及新建。创建字段 id、persona。
- POST /residents/{id}/chat 传 request_id、text，选填 allow_memory_tool。每个新消息用独立请求 ID。保存后同居民同 ID 同文本复用结果。进程异常退出或失败后重新提交仍可能产生费用。
- POST /residents/{id}/memory 传 topic、fact、source。source 必须是同居民已完成的 request_id。相同主题追加修订，空 fact 停用。修订保留原始记录，近期原始对话仍可能包含旧信息。
- GET /residents/{id}/records/turn 或 memory 或 attempt 查看各类最近 100 条数据。聊天携带最近 8 轮和最多 6 条主题匹配记忆。
- 工具仅支持一次只读 recall。模型 HTTP 失败按顺序换线，工具执行后复用已有结果重新请求模型。无效工具参数会终止本轮。各线路各试一次，每次 HTTP 读写超时 35 秒。禁止直接套用到有副作用的工具。

## 后续重写范围

1. 核心调度继续实现流式对话、取消、工具权限和执行记录、跨端身份、预算及故障隔离。
2. 记忆继续实现事件提取、语义检索、纠错、跨端授权共享、原文追溯与遗忘。用同一批脱敏案例比较召回准确度、误记、跨居民泄漏和成本。
3. 旧系统通过只读适配器并行对照，核验备份、恢复、权限后再决定迁移。QQ、Live2D、B站、语音及小屋画面暂未接入。
