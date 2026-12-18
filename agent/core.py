"""核心循环：感知 → 事件触发 → 上下文 → ReAct → 记忆。"""
import json
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

import config as cfgmod
import wecom
import bootstrap
from state import State
import tools
import llm

CFG = cfgmod.load_config()
STATE = State(CFG["db_path"])


def refresh_runtime():
    """每轮从数据库(cfg_*表)刷新配置，使前端改动即时生效。"""
    global CFG
    CFG = cfgmod.reload_config()
    tools.CFG = CFG
    tools.ISSUE_TYPES = list(CFG.get("issue_keywords", {}).keys())
    # 前端保存配置后，新增/改名的群或负责人可能尚未解析出企微ID：
    # 自动解析待解析项，避免最新前端配置因缺 chat_id/userid 而不生效。
    try:
        need_resolve = any(
            g.get("enabled") and not g.get("chat_id") for g in STATE.get_cfg_groups()
        ) or any(
            d.get("enabled") and (d.get("owner_name") or "").strip() and not d.get("owner_userid")
            for d in STATE.get_cfg_departments()
        )
        if need_resolve:
            bootstrap.resolve_all()
    except Exception as e:
        _log(f"[WARN] auto resolve failed: {str(e)[:150]}")
    bootstrap._sync_runtime(STATE)

SYSTEM_PROMPT = """你是食材配送企业的客诉处理助手。你通过调用工具完成工作，不要直接写库或发消息，只能调用工具。

规则：
1. 判断每条新消息是否客诉：`new_messages` 均来自客户群，结合语义和上下文，不要只看关键词。闲聊、打招呼、加单不是客诉。
2. 不确定的消息：调用 ask_sender 在群里@发送者问"这条我们理解为需要改进的问题，方便明确一下还需要改进的地方吗？"，不要直接建单。等其回复明确后再判断。
3. 确认客诉：调用 create_complaint 为本条消息独立建单（传 source_msg_id 去重，issue_type 从9类中选，responsible_depts 从上下文的 departments 按 issue_types 匹配填入）。
   - 每一条新的客诉消息都必须有自己独立的工单号；只有同一 source_msg_id 才是重复，系统会自动去重；不要自行判断"重复"而漏建单。
   - 建单时代码会按关键词与配置自动校正问题类别与责任部门；复发标记由 create_complaint 内部自动完成，不要为通知或对客回复调用 query_similar 检索历史。
   - **每条客诉必须独立建单、独立处理**：严格按该条消息本身的商品和问题判断，绝不能把别的客诉（如白菜、鸡翅根、番茄）的内容张冠李戴到当前这条。
   - **description 只写客户真实表述**：去掉任何测试标识、批次号、内部代号（如【端到端复测】【测试】XXX-2026X 之类），系统也会自动净化，但你传入时就要干净。
   - 分类以问题现象为准：腐烂/发黑/异味→品质不良；少件/数量不对→数量短缺；发错/品牌不符→错发/品牌不符；有虫/蚯蚓/脏/异物→异物卫生；退货换货诉求→退换要求（仅在没有更具体的品质/异物/数量等问题时才算退换要求）。责任部门必须与所选类别的责任部门一致（代码会按配置校正）。
4. **建单优先，禁止无效搜索**：create_complaint 是本流程的核心动作。负责人信息（owner）为空或未配置时照常建单，不因找不到负责人而反复搜索。**严禁为同一目的重复调用同一工具**：search_contact 每条客诉最多调用 1 次，无论结果如何都不得再次调用；找不到负责人不影响建单。
5. **建单后立即标准受理答复 + 私聊负责人**：调用 send_message(purpose=notify, chat_id=本条消息来源群, complaint_id=刚建单号, at_name=客户姓名)，content 可留空。
   - 系统会自动检测本单问题类别，使用前端配置的该类标准受理话术（仅"已收到/正在核实"，不含处理结论）在客户群 @客户 回复；不得自己另写承诺、原因、方案或结论。
   - 同时系统会自动给对应责任部门负责人发私聊通知，通知只包含本单信息——客户、客诉内容、问题类别、相关责任部门、处理截止时间；不包含工单编号，也不做历史客诉检索。负责人直接回复该私聊提交反馈，不会在客户群反馈。
   - 通知内容与工单强绑定，禁止混淆工单，禁止夹带任何测试标识；通知中不得包含原因/方案/主责等反馈内容。
6. **负责人反馈判定（极其重要）**：负责人反馈只从私聊消息 `owner_feedback_messages` 中获取——责任部门负责人收到私聊通知后**直接回复单聊**，不经过客户群；群聊里的任何消息都不作为负责人反馈来源。
   - `owner_feedback_messages` 是负责人私聊，不是客户客诉，**绝不要为它们调用 create_complaint**。
   - 只有责任部门负责人本人、明确针对某工单的私聊回复才算有效反馈。反馈必须同时包含：①原因 ②解决方案 ③主责部门，三要素。
   - 通知中不带工单编号：请依据每条私聊的 `pending_complaints`（该负责人名下待反馈客诉）与回复语义，判断对应哪条客诉；不得要求负责人提供工单号。
   - **必须等负责人真实主动回复**：系统只发通知，绝不代负责人编写、推测或发送反馈；如果上下文里没有负责人私聊入站消息，只能保持等待或催办，**严禁调用 update_complaint(status=feedback_ok) 或 send_message(final)**。
   - 反馈消息必须是在本单负责人通知发出之后新收到的私聊入站文本；通知自身的回显、系统模板、历史旧消息都不算反馈（系统会按 `notified_at`/`notified_msg_pk` 校验拒绝）。
   - **三要素必须逐字来自负责人的真实回复原文**，不得用标准话术模板、历史客诉、常识或你自己的推测填充；不得把通知里的占位词（如“原因/方案/主责部门”）当成反馈内容。
   - 缺任一要素：调用 mark_feedback_invalid 告知负责人补充（系统会私聊负责人），不要标记完成。
   - 三要素齐全：调用 update_complaint(status=feedback_ok, complaint_id=对应客诉, feedback_msg_id=该条负责人私聊消息的 msg_id, root_cause=..., solution=..., owner_dept=...)。`feedback_msg_id` 必填；root_cause/solution/owner_dept 必须原样摘录该消息中的对应原文；代码会回查该私聊消息及通知时间校验，非原文、来源不符、早于通知、或该消息已被其他工单使用都会被拒绝。
   - **严禁把负责人反馈、内部工单、催办内容发到客户群**；客户群只发标准受理答复(notify)、追问(ask)、最终对客回复(final)。
7. 待催办/待升级清单中的客诉：分别调用 send_message(purpose=reminder) 催办，或 escalate 升级管理员。催办/升级属于内部沟通，不得发到客户群（只能私聊负责人或管理员）；催办内容只说明客诉情况与处理截止时间，不得带工单编号。
8. **对客最终结果（极其重要）**：只有 update_complaint(feedback_ok) 已成功、且 customer_replied 尚为 0 的客诉才可对客回复。
   - 调用 send_message(purpose=final, complaint_id=本单号, chat_id=必须等于本单原客户群 chat_id, at_name=客户姓名)，content 可留空。
   - 系统会仅基于「本单客户原文 + 负责人真实反馈三要素」由模型生成并发送最终对客回复；你不要自行编造原因/方案/结果，不要检索数据库、历史客诉或调用 query_similar，不要在回复里出现工单编号或内部字样。
   - 若 send_message(final) 返回失败（例如尚未 feedback_ok、群不匹配），不得调用 update_complaint(closed)。
   - 发送成功后调用 update_complaint(status=closed) 闭环；每单 final 只会发一次。
9. 所有写操作必须通过工具。不确定的、高风险的先记日志，不要臆造。
10. 每次只处理本轮上下文里列出的待办，不要重复处理已处理的客诉。若某工具已调用过且目的未变，不要再次调用；把已有结果当作既定事实继续推进流程。
"""


# ---------------- 感知 ----------------
class Observation:
    def __init__(self):
        self.new_messages = []
        self.owner_messages = []  # 负责人私聊反馈（单聊，不来自客户群）
        self.due_reminder = []
        self.due_escalation = []
        self.awaiting_reply = []
        self.pending_final = []  # 负责人已反馈、但尚未对客回复的工单
        self.report_due = False
        self.errors = []

    def has_work(self):
        return bool(self.new_messages or self.owner_messages or self.due_reminder
                    or self.due_escalation or self.awaiting_reply
                    or self.pending_final or self.report_due)

    def summary(self):
        return (f"new_msgs={len(self.new_messages)} owner_msgs={len(self.owner_messages)} "
                f"remind={len(self.due_reminder)} escalate={len(self.due_escalation)} "
                f"awaiting={len(self.awaiting_reply)} final={len(self.pending_final)} "
                f"report={self.report_due}")


def _is_self_echo(chat_id, content, send_time=None):
    """企微会把自己发出的消息回显成授权用户消息（私聊也无方向字段），

    与本地 outbound 记录按标准化文本比对，避免把自己的通知/催办/回复
    当成客户客诉或负责人反馈。不再受 300 秒窗口限制。
    """
    return tools.is_outbound_echo(chat_id, content)


def perceive(readonly=False):
    obs = Observation()
    # 拉群增量消息
    for g in STATE.get_groups():
        since = g.get("last_cursor_time")
        begin = since or (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
        try:
            msgs = wecom.list_messages(g["chat_id"], begin)
        except Exception as e:
            obs.errors.append(f"群 {g['chat_name']} 拉取失败: {str(e)[:100]}")
            continue
        newest = begin
        for m in msgs:
            send_time = m.get("send_time", "")
            if send_time > newest:
                newest = send_time
            msg_id = m.get("msg_id") or hashlib_md5(str(m))
            if STATE.message_exists(msg_id):
                continue
            content, msg_type, paths = "", m.get("msg_type", "text"), []
            if "text" in m:
                content = m["text"].get("content", "")
            elif "image" in m:
                try:
                    paths = [wecom.get_media(m["image"]["media_id"], CFG["media_dir"])]
                    content = "[图片]"
                except Exception as e:
                    content = "[图片-识别失败]"
                    obs.errors.append(f"图片下载失败: {str(e)[:80]}")
            elif "voice" in m:
                content = "[语音-待转写]"
            elif "mixed" in m:
                content = "[图文混排] " + json.dumps(m["mixed"], ensure_ascii=False)[:500]
            elif "file" in m:
                content = "[文件] " + str(m["file"].get("file_name", ""))
            # 跳过机器人自己发出的群消息回显（企微会回显成授权用户消息）
            if msg_type == "text" and _is_self_echo(g["chat_id"], content, send_time):
                continue
            if not readonly:
                STATE.insert_message(msg_id, g["chat_id"], "inbound",
                                     m.get("user_name", "未知"), msg_type, content,
                                     m.get("send_time", STATE.now()))
            obs.new_messages.append({
                "msg_id": msg_id, "chat_id": g["chat_id"], "chat_name": g["chat_name"],
                "sender": m.get("user_name", "未知"), "type": msg_type,
                "content": content, "time": m.get("send_time", ""),
                "image_paths": paths,
            })
        if not readonly and msgs and newest > begin:
            STATE.update_cursor(g["chat_id"], newest)

    # 拉取负责人私聊反馈（单聊 chat_id = 负责人 userid）
    # 负责人收到私聊通知后直接回复单聊，反馈不再进入客户群。
    owners = {}
    for d in CFG.get("departments", []):
        uid = d.get("owner_userid")
        if not uid:
            continue
        info = owners.setdefault(uid, {"name": d.get("owner_name") or "负责人", "depts": []})
        if d.get("dept_name") and d["dept_name"] not in info["depts"]:
            info["depts"].append(d["dept_name"])
    for uid, info in owners.items():
        row = STATE.get_private_cursor(uid)
        if not row:
            if readonly:
                continue
            row = STATE.ensure_private_cursor(uid, info["name"])
        begin = row.get("last_cursor_time") or (
            datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
        try:
            msgs = wecom.list_messages(uid, begin)
        except Exception as e:
            obs.errors.append(f"负责人[{info['name']}]私聊拉取失败: {str(e)[:100]}")
            continue
        newest = begin
        for m in msgs:
            send_time = m.get("send_time", "")
            if send_time > newest:
                newest = send_time
            msg_id = m.get("msg_id") or hashlib_md5(str(m))
            if STATE.message_exists(msg_id):
                continue
            # 负责人反馈以文本为主；非文本暂不进入反馈判定
            if m.get("msg_type", "text") != "text" or "text" not in m:
                continue
            content = (m["text"] or {}).get("content", "")
            if not content.strip():
                continue
            # 跳过机器人自己发出的私聊通知回显/系统模板（企微会回显成授权用户消息）
            if _is_self_echo(uid, content, send_time):
                continue
            if tools._looks_like_system_notice(content):
                if not readonly:
                    _log(f"[SKIP] 忽略系统模板消息回显 owner={info['name']} content={content[:40]}")
                continue
            if not readonly:
                STATE.insert_message(msg_id, uid, "inbound", info["name"], "text",
                                     content, send_time or STATE.now())
            obs.owner_messages.append({
                "msg_id": msg_id, "chat_id": uid, "owner": info["name"],
                "depts": info["depts"], "content": content,
                "time": send_time or STATE.now(), "chat_type": "private",
            })
        if not readonly and msgs and newest > begin:
            STATE.update_private_cursor(uid, newest)

    # 扫描超时
    now = datetime.now()
    for c in STATE.get_complaints(statuses=["notified", "reminded"]):
        deadline = datetime.strptime(c["deadline"], "%Y-%m-%d %H:%M:%S") if c.get("deadline") else now
        days = CFG["reminder_after_days"]
        if c["status"] == "reminded":
            days = CFG["escalate_after_days"]
        if deadline + timedelta(days=days) <= now:
            item = {"complaint_id": c["complaint_id"], "issue_type": c["issue_type"],
                    "status": c["status"], "deadline": c["deadline"],
                    "responsible_depts": json.loads(c.get("responsible_depts") or "[]")}
            (obs.due_escalation if c["status"] == "reminded" else obs.due_reminder).append(item)

    # 等待追问回复的客诉
    for c in STATE.get_complaints(statuses=["awaiting_reply"]):
        obs.awaiting_reply.append({"complaint_id": c["complaint_id"],
                                   "summary": c.get("summary") or c.get("raw_content")})

    # 负责人已反馈、但还没对客回复的工单（跨轮兜底，避免漏发对客 final）
    for c in STATE.get_complaints(statuses=["feedback_ok"]):
        if not c.get("customer_replied"):
            obs.pending_final.append({
                "complaint_id": c["complaint_id"],
                "issue_type": c.get("issue_type"),
                "chat_id": c.get("source_chat_id"),
                "sender": c.get("sender_name"),
                "owner_dept": c.get("owner_dept"),
                "deadline": c.get("deadline"),
            })

    # 日报/月报触发
    now_dt = datetime.now()
    if now_dt.hour == 8 and now_dt.minute < 3:
        obs.report_due = True
    return obs


def hashlib_md5(s):
    import hashlib
    return hashlib.md5(s.encode("utf-8")).hexdigest()


# ---------------- 上下文 ----------------
def build_context(obs):
    open_c = STATE.get_complaints(statuses=["notified", "reminded", "awaiting_reply", "feedback_ok", "escalated"])
    brief = [{"id": c["complaint_id"], "status": c["status"], "issue_type": c["issue_type"],
              "depts": json.loads(c.get("responsible_depts") or "[]"),
              "summary": (c.get("summary") or c.get("raw_content") or "")[:80],
              "chat_id": c.get("source_chat_id"), "sender": c.get("sender_name"),
              "deadline": c.get("deadline")} for c in open_c[:30]]
    # 为每条负责人私聊附上其名下待反馈客诉（不含对外的编号要求，仅用于模型内部关联）
    waiting = STATE.get_complaints(statuses=["notified", "reminded"])
    owner_feedback_ctx = []
    for m in obs.owner_messages[:CFG["max_messages_per_round"]]:
        item = dict(m)
        mdepts = set(m.get("depts") or [])
        cands = []
        for c in waiting:
            cdepts = set(json.loads(c.get("responsible_depts") or "[]"))
            if mdepts and cdepts and not (mdepts & cdepts):
                continue
            cands.append({"id": c["complaint_id"], "issue_type": c.get("issue_type"),
                          "summary": (c.get("summary") or c.get("raw_content") or "")[:80],
                          "depts": sorted(cdepts), "deadline": c.get("deadline")})
        item["pending_complaints"] = cands[:5]
        owner_feedback_ctx.append(item)
    ctx = {
        "current_time": STATE.now(),
        "new_messages": obs.new_messages[:CFG["max_messages_per_round"]],
        "owner_feedback_messages": owner_feedback_ctx,
        "pending_reminder": obs.due_reminder,
        "pending_escalation": obs.due_escalation,
        "awaiting_reply": obs.awaiting_reply,
        "pending_final": obs.pending_final,
        "open_complaints": brief,
        "issue_types": list(CFG.get("issue_keywords", {}).keys()),
        "departments": [{"dept": d["dept_name"], "owner": d.get("owner_name"),
                         "issues": d.get("issue_types", [])} for d in CFG.get("departments", [])],
        "std_replies": CFG.get("std_replies", {}),
        "errors": obs.errors,
    }
    return json.dumps(ctx, ensure_ascii=False, indent=1)


# ---------------- ReAct ----------------
def react_loop(context):
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": context},
    ]
    steps = 0
    # 防死循环：统计只读工具调用次数，同一只读工具超过阈值后强制提示改用写动作推进
    read_tools = {"search_contact", "get_complaint", "query_similar", "get_new_messages"}
    call_counts = {}
    while steps < CFG["max_react_steps"]:
        steps += 1
        choice = llm.chat(messages, tools=llm.TOOL_SCHEMAS)
        calls = llm.parse_tool_calls(choice)
        if not calls:
            return {"done": True, "steps": steps,
                    "summary": choice.get("message", {}).get("content", "")[:500]}
        # 若同一只读工具用相同参数重复调用，覆写为强制推进提示（不执行重复工具）。
        # 注意：不同工单/不同参数的查询是正常需求（如批量 get_complaint），不得拦截。
        forced = False
        for c in calls:
            if c["name"] in read_tools:
                key = (c["name"], json.dumps(c["arguments"], ensure_ascii=False,
                                             sort_keys=True, default=str))
                call_counts[key] = call_counts.get(key, 0) + 1
                if call_counts[key] > 1:
                    forced = True
        # 把 assistant 的 tool_calls 原样回灌（DeepSeek 要求）
        messages.append({"role": "assistant", "content": choice["message"].get("content") or "",
                         "tool_calls": choice["message"]["tool_calls"]})
        if forced:
            hint = ("系统提示：同一查询已重复调用，相关信息已足够。"
                    "请停止重复查询，直接调用下一步写动作（create_complaint / send_message / update_complaint）推进流程；"
                    "若还有不同工单未处理，请用不同参数分别查询。")
            for c in calls:
                messages.append({"role": "tool", "tool_call_id": c["id"],
                                 "content": json.dumps({"ok": False, "error": "重复调用已拦截",
                                                        "hint": hint}, ensure_ascii=False)})
            messages.append({"role": "user", "content": hint})
            continue
        for c in calls:
            result = tools.execute(c["name"], c["arguments"])
            messages.append({"role": "tool", "tool_call_id": c["id"],
                             "content": json.dumps(result, ensure_ascii=False, default=str)})
    return {"done": False, "steps": steps, "summary": "max_steps_exceeded"}


# ---------------- 日志 ----------------
def _log(line):
    f = Path(CFG["log_dir"]) / f"core_{datetime.now():%Y-%m-%d}.log"
    with open(f, "a", encoding="utf-8") as fp:
        fp.write(f"[{STATE.now()}] {line}\n")


def run_once(dry_run=False):
    """跑一轮完整流程。dry_run=True 时不调用模型，只做感知。"""
    t0 = time.time()
    refresh_runtime()  # 前端配置改动即时生效
    obs = perceive(readonly=dry_run)
    if not obs.has_work():
        _log(f"idle | {obs.summary()}")
        return {"idle": True, "obs": obs.summary()}

    if dry_run:
        _log(f"dry-run | {obs.summary()}")
        return {"dry_run": True, "obs": obs.summary(), "context": build_context(obs)}

    try:
        outcome = react_loop(build_context(obs))
        _log(f"cycle | {obs.summary()} | steps={outcome['steps']} done={outcome['done']}")
        return {"idle": False, "obs": obs.summary(), "outcome": outcome,
                "elapsed": round(time.time() - t0, 1)}
    except Exception as e:
        _log(f"[FATAL] cycle failed: {type(e).__name__}: {str(e)[:200]}")
        return {"idle": False, "obs": obs.summary(), "error": str(e)[:200]}


def run_forever():
    _log("=== agent started ===")
    while True:
        start = time.time()
        try:
            run_once()
        except Exception as e:
            _log(f"[FATAL] unhandled: {type(e).__name__}: {str(e)[:200]}")
        elapsed = time.time() - start
        remain = CFG["poll_interval_seconds"] - elapsed
        if remain > 0:
            time.sleep(remain)
