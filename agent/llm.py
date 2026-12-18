"""LLM 层：DeepSeek OpenAI 兼容接口、function calling、JSON 校验、重试退避。"""
import json
import time
import requests
import config as cfgmod

CFG = cfgmod.load_config()

TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "get_new_messages",
        "description": "获取指定群或全部群的近期消息。只读。",
        "parameters": {"type": "object", "properties": {
            "chat_id": {"type": "string", "description": "群ID，不传则查全部"},
            "since": {"type": "string", "description": "起始时间 YYYY-MM-DD HH:MM:SS"},
            "limit": {"type": "integer"}}}}} ,
    {"type": "function", "function": {
        "name": "get_complaint",
        "description": "按编号查询客诉当前状态与详情。只读。",
        "parameters": {"type": "object", "properties": {
            "complaint_id": {"type": "string"}}, "required": ["complaint_id"]}}} ,
    {"type": "function", "function": {
        "name": "query_similar",
        "description": "查询同类历史客诉，仅用于内部复发统计参考。只读。严禁把历史客诉内容用于负责人通知或对客最终回复；建单时 create_complaint 内部已自动判定复发，无需为通知/对客回复调用本工具。",
        "parameters": {"type": "object", "properties": {
            "issue_type": {"type": "string"}, "exclude_id": {"type": "string"}},
            "required": ["issue_type"]}}} ,
    {"type": "function", "function": {
        "name": "search_contact",
        "description": "按姓名/别名/拼音搜索企业微信联系人，用于定位负责人。只读。",
        "parameters": {"type": "object", "properties": {
            "keyword": {"type": "string"}}, "required": ["keyword"]}}} ,
    {"type": "function", "function": {
        "name": "create_complaint",
        "description": "创建一条客诉工单。确认是客诉才调用。",
        "parameters": {"type": "object", "properties": {
            "description": {"type": "string"},
            "issue_type": {"type": "string", "enum": list(CFG.get("issue_keywords", {}).keys())},
            "source_chat_id": {"type": "string"},
            "sender_name": {"type": "string"},
            "source_msg_id": {"type": "string"},
            "responsible_depts": {"type": "array", "items": {"type": "string"}},
            "improvement_request": {"type": "string"},
            "summary": {"type": "string"}},
            "required": ["description", "issue_type", "source_chat_id", "sender_name"]}}} ,
    {"type": "function", "function": {
        "name": "send_message",
        "description": "向指定会话发消息。purpose: notify/reminder/escalate/final。customer 群只允许对客消息 notify/final/ask；内部催办/升级/反馈提醒只能私聊，严禁发到客户群。notify 必须传 complaint_id=刚建单号：系统自动按本单问题类别发送配置的标准受理话术（仅已收到/正在核实），并自动私聊对应责任部门负责人（通知含客户、客诉内容、问题类别、相关责任部门、处理截止时间；不含工单编号、不检索历史）；content 可留空。final 必须传 complaint_id 且 chat_id 必须等于本单原客户群，且必须已有负责人通知后主动私聊回复并校验落库(feedback_ok)的 feedback_msg_id 来源，最终回复由系统基于本单原文和负责人反馈自动生成，content 可留空。at_name 填客户姓名（不是userid），用于群内@显示。",
        "parameters": {"type": "object", "properties": {
            "chat_id": {"type": "string"}, "content": {"type": "string"},
            "complaint_id": {"type": "string"}, "at_name": {"type": "string"},
            "purpose": {"type": "string", "enum": ["notify", "reminder", "escalate", "final"]}},
            "required": ["chat_id"]}}} ,
    {"type": "function", "function": {
        "name": "update_complaint",
        "description": "更新客诉状态、原因、方案、主责部门。status=feedback_ok 时：feedback_msg_id 必填，必须指向负责人本单通知发出之后、由负责人私聊主动发来的入站消息；root_cause/solution/owner_dept 必须逐字来自该消息原文，不得是占位词/通知回显/历史消息；代码会回查消息与通知时间校验，缺失或非原文会被拒绝。没有负责人新增私聊回复时不得调用 feedback_ok/final。status=closed 必须在最终对客回复 send_message(final) 成功发出之后调用。",
        "parameters": {"type": "object", "properties": {
            "complaint_id": {"type": "string"},
            "status": {"type": "string", "enum": ["notified", "awaiting_reply", "feedback_ok", "reminded", "escalated", "closed", "invalid"]},
            "root_cause": {"type": "string"}, "solution": {"type": "string"},
            "owner_dept": {"type": "string"},
            "feedback_msg_id": {"type": "string"},
            "responsible_depts": {"type": "array", "items": {"type": "string"}}},
            "required": ["complaint_id"]}}} ,
    {"type": "function", "function": {
        "name": "mark_feedback_invalid",
        "description": "反馈缺少原因/方案/主责三要素时，私聊通知负责人补充（绝不发到客户群）。",
        "parameters": {"type": "object", "properties": {
            "complaint_id": {"type": "string"},
            "missing": {"type": "array", "items": {"type": "string"}}},
            "required": ["complaint_id", "missing"]}}} ,
    {"type": "function", "function": {
        "name": "escalate",
        "description": "客诉超时且多次催办无果时，升级通知管理员。",
        "parameters": {"type": "object", "properties": {
            "complaint_id": {"type": "string"}, "reason": {"type": "string"}},
            "required": ["complaint_id", "reason"]}}} ,
    {"type": "function", "function": {
        "name": "ask_sender",
        "description": "不确定是否客诉时，在群里@发送者追问改进点。不要默认建单。",
        "parameters": {"type": "object", "properties": {
            "chat_id": {"type": "string"}, "sender_name": {"type": "string"},
            "question": {"type": "string"}, "complaint_id": {"type": "string"}},
            "required": ["chat_id", "sender_name", "question"]}}} ,
    {"type": "function", "function": {
        "name": "generate_report",
        "description": "生成月度客诉汇总 Markdown 文件。",
        "parameters": {"type": "object", "properties": {
            "month": {"type": "string", "description": "YYYY-MM"}}}}} ,
]


class LLMError(Exception):
    pass


def _post(payload, timeout=120):
    url = CFG["base_url"].rstrip("/") + "/chat/completions"
    headers = {"Authorization": "Bearer " + CFG["api_key"],
               "Content-Type": "application/json"}
    r = requests.post(url, headers=headers, json=payload, timeout=timeout)
    data = r.json()
    if r.status_code != 200:
        raise LLMError(f"HTTP {r.status_code}: {str(data)[:200]}")
    return data["choices"][0]


def chat(messages, tools=None, temperature=0.2, max_tokens=2048):
    payload = {
        "model": CFG["model"],
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    last_err = None
    for attempt in range(3):
        try:
            return _post(payload)
        except Exception as e:
            last_err = e
            if attempt < 2:
                time.sleep(2 ** attempt)
    raise LLMError(f"重试3次后失败: {str(last_err)[:200]}")


def polish_owner_notice(customer, raw_complaint, issue_type):
    """把一条客诉原文润色成发给责任部门负责人的客诉描述（只基于本单原文）。

    只做表达优化，不新增事实、不检索历史、不带工单编号；
    失败返回空串，由调用方回退到结构化模板。
    """
    prompt = (
        "你是食材配送企业的客诉处理助手。请把下面这条客户客诉，改写成一句发给责任部门负责人的客诉描述。\n"
        "要求：\n"
        "- 必须明确写出「客户（谁）」和「出现了什么问题（现象+诉求）」；\n"
        "- 只使用客诉原文给定的事实，禁止编造原因、解决方案、责任部门，禁止推测历史或复发情况；\n"
        "- 不要输出工单号、标题、序号、markdown 或任何解释；\n"
        "- 语气简洁、专业，一句话即可，不超过 80 个字。\n\n"
        f"客户：{customer}\n"
        f"问题类别：{issue_type}\n"
        f"客诉原文：{raw_complaint}"
    )
    try:
        choice = chat([{"role": "user", "content": prompt}], tools=None,
                      temperature=0.3, max_tokens=200)
        text = (choice.get("message", {}).get("content") or "").strip()
        return text.strip('"').strip("'").strip()
    except Exception:
        return ""


def compose_final_reply(customer, raw_complaint, issue_type, root_cause, solution, owner_dept):
    """基于「本单客户原文 + 负责人真实反馈三要素」生成对客最终回复。

    只输入本条客诉自身信息，不查询数据库、不引用历史客诉/其他工单/工单编号；
    AI 只做对客语气优化，事实严格限定在给定三要素内。失败返回空串由调用方回退模板。
    """
    prompt = (
        "你是食材配送企业的客服。请根据负责人针对本条客诉给出的真实反馈，"
        "写一条发到客户群的最终处理回复。\n"
        "硬性要求：\n"
        "- 只能使用下方「客户原文」与「负责人反馈三要素」里的事实，不得编造原因、方案、结果或额外补偿；\n"
        "- 必须让客户看懂原因、解决方案、由哪个部门负责跟进；\n"
        "- 禁止提及历史客诉、复发、其他工单、同类案例、数据库；\n"
        "- 禁止出现工单编号（CS-...）、『负责人反馈』『工单』『主责部门』等内部字样，"
        "不要用【】标题、分点编号或 markdown；\n"
        "- 以『您好』开头，语气诚恳、简洁，150字以内，只输出给客户看的正文。\n\n"
        f"客户：{customer}\n"
        f"问题类别：{issue_type}\n"
        f"客户原文：{raw_complaint}\n"
        f"负责人反馈原因：{root_cause}\n"
        f"负责人反馈方案：{solution}\n"
        f"负责人反馈主责部门：{owner_dept}"
    )
    try:
        choice = chat([{"role": "user", "content": prompt}], tools=None,
                      temperature=0.2, max_tokens=300)
        text = (choice.get("message", {}).get("content") or "").strip()
        return text.strip('"').strip("'").strip()
    except Exception:
        return ""


def parse_tool_calls(choice):
    msg = choice.get("message", {})
    calls = msg.get("tool_calls") or []
    out = []
    for c in calls:
        fn = c.get("function", {})
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}
        out.append({"id": c.get("id"), "name": fn.get("name"), "arguments": args})
    return out
