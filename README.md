# 食材配送客诉自动处理 Agent

基于企业微信 + DeepSeek + SQLite 的本地常驻客诉处理助手。系统实时感知客户群消息，自动识别客诉、分类建单、在客户群发送对应类别的标准受理答复、私聊通知责任部门负责人；负责人通过私聊提交真实反馈三要素后，系统再生成对客最终回复并在原群闭环。

## 处理流程

```
客户群消息
   │
   ▼
识别客诉 ──▶ 按问题类别匹配责任部门 ──▶ 独立建单（SQLite）
   │
   ├──▶ 客户群：发送该问题类别的标准受理答复（仅“已收到/正在核实”）
   │
   └──▶ 负责人私聊：发送本单处理通知（客户、客诉内容、类别、责任部门、截止时间）
                         │
                         ▼
              负责人主动私聊回复：原因 / 方案 / 主责部门
                         │
                         ▼
              原文回查校验并落库（feedback_ok）
                         │
                         ▼
              模型基于本单原文 + 负责人真实反馈优化最终回复
                         │
                         ▼
              发回原客户群并闭环（closed）
```

## 核心特性

- **配置界面**：浏览器配置监控群、部门负责人、问题类别、责任部门、关键词和标准话术，保存至 SQLite。
- **动态生效**：每轮自动读取最新配置；前端保存后无需重启（轮询间隔除外）。
- **负责人私聊反馈**：内部通知、催办、补充提醒均走私聊，绝不发到客户群。
- **反馈强校验**：三要素必须逐字来自负责人私聊入站消息，且晚于本单通知时间、不可跨单复用。
- **最终回复门禁**：仅 `feedback_ok` 且未对客回复的工单可调用最终回复，目标群必须为本单原客户群，单次幂等。
- **统计与月报**：支持当日统计、状态查询与月报生成。
- **回归测试**：内置多组测试，覆盖分类、通知、反馈门禁、串台防护和完整闭环。

## 目录结构

```
.
├── README.md                  # 项目总览
├── .gitignore
└── agent/
    ├── main.py                # 命令行入口
    ├── core.py                # 主循环、感知、上下文与 ReAct
    ├── tools.py               # 工具实现（建单、通知、反馈校验、最终回复等）
    ├── llm.py                 # DeepSeek 模型调用与工具 Schema
    ├── state.py               # SQLite 初始化、迁移与数据访问
    ├── config.py              # 配置加载（.env + config.yaml + 数据库配置）
    ├── config.yaml            # 基础参数、安全开关、默认配置
    ├── wecom.py               # 企业微信 CLI 封装
    ├── bootstrap.py           # 群名/负责人到企微 ID 的解析与同步
    ├── webui_server.py        # 配置服务后端 API
    ├── web/index.html         # 配置界面
    ├── seed_config.py         # 默认问题类别配置导入
    ├── test_*.py              # 回归测试
    └── README.md              # Agent 详细使用说明
```

## 快速开始

### 1. 准备环境

- Python 3.10+
- 已安装并授权可用的 `wecom-cli`
- DeepSeek API Key
- 在 `agent/.env` 中配置（参考 `agent/.env` 变量名，密钥不要提交到仓库）：

```dotenv
DEEPSEEK_API_KEY=your_api_key
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-chat
```

### 2. 启动配置界面

```bash
cd agent
python main.py web
```

浏览器打开 <http://127.0.0.1:8765>，配置：

1. 监控的群聊
2. 各部门负责人
3. 问题类别、责任部门、关键词与标准回复

保存配置后点击「解析企微ID」，确保群和负责人均匹配成功。

### 3. 启动 Agent

```bash
cd agent
python main.py start
```

默认按配置的轮询间隔运行；`Ctrl+C` 可停止，状态已持久化在 SQLite 中。

## 常用命令

| 命令 | 说明 |
|---|---|
| `python main.py web` | 启动本地配置界面 |
| `python main.py start` | 常驻运行 |
| `python main.py once` | 执行一轮完整流程 |
| `python main.py dry` | 仅感知消息，不调用模型、不发送 |
| `python main.py status` | 查看统计、游标与最近动作 |
| `python main.py report` | 生成当月月报 |
| `python main.py test` | 安全联调（拦截真实发送） |
| `python main.py seed-config` | 导入默认问题类别配置 |

## 测试

```bash
cd agent
python test_feedback_gate.py
python test_guard.py
python test_private_feedback.py
python test_full.py
python test_react.py
```

测试默认使用独立数据库并拦截真实外发，不会污染生产数据。

## 安全与合规

- `.env`、SQLite 数据库、备份、日志、媒体文件和内部设计文档已通过 `.gitignore` 排除。
- 负责人通知不含工单编号，不检索历史案例。
- 负责人反馈必须来自真实私聊消息并通过原文与时间校验。
- 未收到负责人真实反馈前，不会向客户群发送原因、方案或处理结论。

更多配置与文件说明见 [agent/README.md](agent/README.md)。
