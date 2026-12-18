# 客诉 mini agent — 使用说明

## 一、配置界面（推荐，先做这一步）

所有配置都在浏览器界面里完成，保存到本地 SQLite 数据库；agent 运行时自动读取，**无需手改 config.yaml**。

```bash
cd C:\Users\Admin\WorkBuddy\2026-12-09-19-08-11\agent
python main.py web
```

浏览器打开 **http://127.0.0.1:8765** ，按界面三个区配置：

> 如果不想保留命令行窗口，可直接双击 `agent\启动配置服务.vbs`（隐藏后台启动配置服务，双击后无窗口）。首次打开或重启电脑后需先启动它，再在前端点击保存；脚本会自动查找 `pythonw.exe` 并自检 `/api/status`，失败会弹窗提示原因。
>
> 该脚本优先通过 Windows 计划任务 `ComplaintAgentConfigUI`（无开机触发器，仅手动运行）启动配置服务，进程独立于终端会话，不会因关闭命令行/IDE 而退出；重启电脑后双击一次即可重新启动。

1. **监控的群聊**：填群名称（可加客户名）。如需从企微现有群里选，先别手填，可用接口查看。
2. **各部门负责人**：7 个部门已预置，填入负责人企微用户名/姓名。
3. **问题类别与责任部门**：已根据《客诉登记-问题汇总.xlsx》预置 9 类问题、责任部门、关键词、标准回复，可按需增删改。

> 高级设置模块已移除：管理员、轮询间隔、时间参数、自动发送开关现在统一在 `agent/config.yaml` 里维护，前端不再提供入口。

配好后点右下角 **「保存全部配置」**，再点 **「解析企微ID」**（把群名→群ID、用户名→userid 匹配出来，界面会显示是否匹配成功）。解析失败通常是群名写错、或该群近 6 天无消息、或通讯录用户名不一致。

> 只有解析成功的群才会被 agent 监控；负责人只有解析出 userid 才能收到通知。

## 二、启动 agent（命令行，不自动开机启动）

```bash
python main.py start
```

按 `Ctrl+C` 停止，状态已落库，可随时重启。agent 每轮开始都会重新读数据库配置，**界面改完配置无需重启 agent**（轮询间隔除外，需重启生效）。

> 负责人通知与反馈都走私聊：客诉建单后系统私聊责任人，责任人**直接回复该单聊**提交「原因/方案/主责部门」，系统从私聊读取反馈；客户群里不会出现负责人反馈或内部催办内容（群内只发对客通知与对客回复）。

## 三、可用命令

| 命令 | 作用 |
|---|---|
| `python main.py web` | 启动配置界面（http://127.0.0.1:8765），可加端口参数如 `web 8766` |
| `python main.py seed-config` | 重新导入 Excel 的 9 类问题配置（仅空表时导入，不覆盖界面修改） |
| `python main.py init` | 兼容旧入口：解析配置中的 ID 并初始化基础数据 |
| `python main.py dry` | 只感知不调模型，查看本轮会拉到哪些消息 |
| `python main.py once` | 跑一轮完整流程（真实调用模型与发送） |
| `python main.py start` | 常驻运行，默认每 2 分钟一轮 |
| `python main.py status` | 查看客诉统计、群游标、最近动作 |
| `python main.py report` | 生成当月月报 md |
| `python main.py test` | 安全联调（劫持发送，验证判断链路，不发真消息） |

## 四、文件说明

| 文件 | 作用 |
|---|---|
| `.env` | DeepSeek API Key（不写死在代码里） |
| `config.yaml` | 底层配置（路径、间隔、管理员、安全开关等）；群/负责人/问题类别以界面+数据库为准 |
| `config.py` | 配置读取：合并 yaml 与数据库 cfg_* 表 |
| `state.py` | SQLite 建表与 CRUD（含前端配置表 cfg_*） |
| `wecom.py` | 企业微信 CLI 封装 |
| `tools.py` | 11 个工具实现 |
| `llm.py` | DeepSeek function calling |
| `core.py` | 主循环与 ReAct（每轮刷新配置） |
| `bootstrap.py` | 配置解析（群名→chat_id、用户名→userid） |
| `webui_server.py` | 配置界面的后端 API 服务 |
| `web/index.html` | 配置界面前端页面 |
| `seed_config.py` | Excel 9 类问题配置导入 |
| `main.py` | 命令行入口 |
| `complaints.db` | SQLite 数据库（配置与运行数据都在此） |
| `logs/` `月报/` `media/` | 日志 / 月报 / 下载媒体 |

## 五、配置如何生效

```
浏览器界面 ──保存──> SQLite cfg_* 表
                        │
agent 每轮开始 ──refresh──> 读取 cfg_* 表 → 合并为运行时配置 → 采集/判断/通知
```

- 界面保存后立即写入数据库；
- agent 每轮（默认 2 分钟）开始自动刷新配置，所以**界面改完无需重启 agent**；
- 唯一例外：轮询间隔 `poll_interval_seconds` 需重启 agent 生效。

## 六、安全开关与高级参数

管理员、轮询间隔、时间参数、自动发送开关已统一在 `config.yaml` 维护（高级设置模块已移除）：

- `admin.owner_name`：超时升级通知对象；
- `poll_interval_seconds` / `feedback_deadline_days` / `reminder_after_days` / `escalate_after_days`：轮询与催办升级参数；
- `safety`：四个自动发送开关（`true`=自动执行，`false`=记录为 `actions.pending_confirm` 待人工确认、不真发）。

修改这些参数需重启 agent 生效。当前四项均为 `true`（自动执行）。

## 七、注意事项

- 企业微信接口只能拉最近 7 天消息（群名解析也依赖近 6 天有消息），agent 用增量游标只处理新消息；
- 授权过期（850003）会记日志，需机器人创建者重新授权；
- 语音消息目前记录为 `[语音-待转写]`，暂不转写；
- 图片下载到 `media/`，当前标记为 `[图片]`，未做 OCR，后续可接入。
