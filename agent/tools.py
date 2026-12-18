"""工具层：11 个工具的真实实现。模型只提出调用，代码在此校验后执行。"""
import json
import hashlib
from datetime import datetime, timedelta
from pathlib import Path

import wecom
from state import State
import config as cfgmod

CFG = cfgmod.load_config()
STATE = State(CFG["db_path"])

ISSUE_TYPES = list(CFG.get("issue_keywords", {}).keys())


class ToolError(Exception):
    pass


# ---------------- 客诉文本净化与结构化理解 ----------------
import re

# 测试/内部标识：形如【端到端复测 E2E-2026X】【测试】 【UJIAN-2026X】 等，
# 以及独立的批次号 token（FLOW-2026X / ATNAME-2026X / E2E-2026X 等）。
_NOISE_TAG_RE = re.compile(r"【[^】]*(复测|测试|联调|端到端|E2E|FLOW|ATNAME|UJIAN|TEST|DEMO)[^】]*】", re.I)
_NOISE_TOKEN_RE = re.compile(r"\b[A-Z]{2,}-?\d{4}[A-Z]?-?\d*\b")


def clean_complaint_text(text):
    """去除测试标识/批次号等内部噪音，只保留客户真实表述。"""
    if not text:
        return ""
    s = _NOISE_TAG_RE.sub("", text)
    s = _NOISE_TOKEN_RE.sub("", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"^[，,。\s]+", "", s).strip()
    return s


def classify_by_keywords(description):
    """基于配置的 类别→关键词 做确定性初筛，返回 (issue_type, matched_keywords)。

    命中 0 个或歧义时返回 (None, [...])。仅用于校验/兜底模型分类，
    以配置为准，保证「投诉原因 → 正确问题类别」。
    """
    text = clean_complaint_text(description)
    scores = {}
    detail = {}
    for issue, kws in CFG.get("issue_keywords", {}).items():
        hits = [k for k in (kws or []) if k and k in text]
        if hits:
            scores[issue] = len(hits)
            detail[issue] = hits
    if not scores:
        return None, []
    # "退换要求"是客户诉求而非问题根因：若同时命中实质问题类，优先实质问题类。
    substantive = [i for i in scores if i != "退换要求" and i != "其他"]
    pool = substantive if substantive else list(scores)
    best_score = max(scores[i] for i in pool)
    tied = [i for i in pool if scores[i] == best_score]
    # 并列时按具体程度排序，避免"其他"或泛类抢占
    priority = ["异物卫生", "品质不良", "包装资质", "加工不符", "规格不符",
                "错发/品牌不符", "数量短缺", "退换要求", "其他"]
    for p in priority:
        if p in tied:
            return p, detail[p]
    return tied[0], detail[tied[0]]


def std_reply_for(issue_type):
    """按客诉问题类别取前端配置的标准受理话术。

    话术仅表达“已收到/正在核实”，不包含原因、方案、责任部门或处理结论；
    配置缺失时回退到通用受理话术。
    """
    replies = CFG.get("std_replies") or {}
    text = (replies.get(issue_type) or replies.get("其他") or "").strip()
    return text or "您好，您反馈的问题我们已收到，正在核实，稍后回复您。"


def build_final_reply(complaint_id):
    """生成对客最终回复：只使用本单客户原文 + 已落库的负责人真实反馈三要素。

    不查询历史客诉/其他工单，不调用 query_similar，不输出工单编号；
    优先让模型做对客语气优化，失败或输出异常时用三要素模板兜底。
    """
    c = STATE.get_complaint(complaint_id)
    if not c:
        return {"ok": False, "error": "complaint_not_found"}
    root_cause = (c.get("root_cause") or "").strip()
    solution = (c.get("solution") or "").strip()
    owner_dept = (c.get("owner_dept") or "").strip()
    if not (root_cause and solution and owner_dept):
        return {"ok": False, "error": "feedback_not_ready"}
    if not (c.get("feedback_raw") or "").strip():
        return {"ok": False, "error": "feedback_not_from_owner"}

    sender = c.get("sender_name") or "客户"
    raw = c.get("raw_content") or c.get("summary") or ""
    issue = c.get("issue_type") or "其他"
    content = ""
    try:
        import llm
        content = (llm.compose_final_reply(sender, raw, issue, root_cause, solution, owner_dept) or "").strip()
    except Exception as e:
        _log(f"[WARN] compose_final_reply failed: {str(e)[:100]}")

    forbidden = ["CS-", "工单", "负责人反馈", "主责部门", "历史客诉", "复发", "同类案例", "【"]
    if not content or any(w in content for w in forbidden):
        content = (f"您好，关于您反馈的问题，经核实，原因是{root_cause}。"
                   f"处理方案：{solution}，由{owner_dept}负责跟进处理。"
                   f"给您带来的不便敬请谅解。")
    return {"ok": True, "content": content}


def depts_for_issue(issue_type):
    """按配置的 问题类别→责任部门 映射返回部门列表。"""
    out = []
    for d in CFG.get("departments", []):
        if issue_type in (d.get("issue_types") or []):
            out.append(d["dept_name"])
    return out


def build_owner_notice(complaint):
    """生成私聊责任人的客诉处理通知。

    只使用本单自身信息：客户、客诉内容（本单原文润色）、问题类别、
    相关责任部门、处理截止时间。
    不包含工单编号、不检索历史客诉数据库；也不包含原因/方案/主责等反馈字段。
    """
    raw = clean_complaint_text(complaint.get("raw_content") or complaint.get("summary") or "")
    sender = complaint.get("sender_name") or "客户"
    issue = complaint.get("issue_type") or "未分类"
    depts = json.loads(complaint.get("responsible_depts") or "[]")
    deadline = complaint.get("deadline") or "—"

    description = ""
    try:
        import llm
        description = llm.polish_owner_notice(sender, raw, issue) or ""
    except Exception as e:
        _log(f"[WARN] polish_owner_notice failed: {str(e)[:100]}")
    description = (description or "").strip() or f"客户【{sender}】反馈：{raw}"

    lines = [
        "【客诉处理通知】",
        f"客户：{sender}",
        f"客诉内容：{description}",
        f"问题类别：{issue}",
        f"责任部门：{'、'.join(depts) if depts else '待分派'}",
        f"处理截止时间：{deadline}",
        "请直接回复本单聊提交反馈：问题出在哪里、怎么处理、由哪个部门负责（无需在客户群回复）。",
    ]
    return "\n".join(lines)


def _log(msg):
    log_file = Path(CFG["log_dir"]) / f"tools_{datetime.now():%Y-%m-%d}.log"
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")


def _idem_key(tool, complaint_id, content):
    raw = f"{tool}|{complaint_id}|{content}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _check_allowed_chat(chat_id):
    allowed = {g["chat_id"] for g in STATE.get_groups(enabled_only=False)}
    if chat_id not in allowed:
        raise ToolError(f"chat_id 不在白名单: {chat_id}")
    return True


# ============ 只读工具 ============

def get_new_messages(chat_id=None, since=None, limit=50):
    """拉取指定群增量消息（只读；主循环的 perceive 已入库，这里供模型按需再查）。"""
    if chat_id:
        _check_allowed_chat(chat_id)
        return {"ok": True, "messages": STATE.get_recent_messages(chat_id, since, limit)}
    out = []
    for g in STATE.get_groups():
        out.extend(STATE.get_recent_messages(g["chat_id"], since, limit))
    return {"ok": True, "messages": out[:limit]}


def get_complaint(complaint_id):
    c = STATE.get_complaint(complaint_id)
    if not c:
        return {"ok": False, "error": "complaint_not_found"}
    c["responsible_depts"] = json.loads(c.get("responsible_depts") or "[]")
    return {"ok": True, "complaint": c}


def query_similar(issue_type, exclude_id=None, limit=5):
    if issue_type not in ISSUE_TYPES:
        return {"ok": False, "error": "invalid_issue_type"}
    rows = STATE.query_similar(issue_type, exclude_id, limit)
    return {"ok": True, "count": len(rows), "similar": rows,
            "is_recurring": len(rows) > 0}


def search_contact(keyword):
    if not keyword or not keyword.strip():
        return {"ok": False, "error": "empty_keyword"}
    users = wecom.search_contact(keyword.strip())
    return {"ok": True, "users": [
        {"userid": u.get("userid"), "name": u.get("name"),
         "alias": u.get("alias"), "departments": u.get("departments")}
        for u in users[:10]
    ]}


# ============ 写工具 ============

def create_complaint(description, issue_type, source_chat_id, sender_name,
                     source_msg_id=None, image_paths=None, improvement_request=None,
                     summary=None, responsible_depts=None):
    # 1) 净化原文：去除测试标识/批次号等内部噪音
    description = clean_complaint_text(description)
    if not description:
        return {"ok": False, "error": "empty_description"}
    # 2) 基于关键词的确定性分类：保证「投诉原因 → 正确问题类别」，
    #    模型分类与关键词初筛不一致时以关键词为准（配置是真相源）。
    kw_issue, _hits = classify_by_keywords(description)
    if kw_issue:
        issue_type = kw_issue
    if issue_type not in ISSUE_TYPES:
        return {"ok": False, "error": "invalid_issue_type"}
    # 3) 责任部门按「类别→部门」映射确定，避免模型漏传/错传
    depts = depts_for_issue(issue_type) or (responsible_depts or [])
    _check_allowed_chat(source_chat_id)
    if source_msg_id and STATE.complaint_exists_by_source(source_msg_id):
        return {"ok": False, "error": "duplicate_complaint", "source_msg_id": source_msg_id}

    now = datetime.now()
    cid = "CS-" + now.strftime("%Y%m%d") + "-" + hashlib.md5(
        (source_msg_id or description + str(now.timestamp())).encode("utf-8")).hexdigest()[:4].upper()

    rec = {
        "complaint_id": cid,
        "source_msg_id": source_msg_id,
        "created_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "source_chat_id": source_chat_id,
        "source_chat_type": "group",
        "sender_name": sender_name,
        "raw_content": description,
        "image_paths": json.dumps(image_paths or [], ensure_ascii=False),
        "improvement_request": improvement_request,
        "summary": clean_complaint_text(summary) or description[:200],
        "issue_type": issue_type,
        "is_recurring": 0,
        "responsible_depts": json.dumps(depts, ensure_ascii=False),
        "status": "pending",
        "deadline": (now + timedelta(days=CFG["feedback_deadline_days"])).strftime("%Y-%m-%d %H:%M:%S"),
    }
    ok = STATE.insert_complaint(rec)
    if not ok:
        return {"ok": False, "error": "insert_conflict", "complaint_id": cid}

    # 重复客诉判定 + 历史统计
    similar = query_similar(issue_type, exclude_id=cid)
    is_recurring = bool(similar.get("is_recurring"))
    if is_recurring:
        STATE.update_complaint(cid, {"is_recurring": 1})
        for d in responsible_depts or []:
            STATE.insert_history_stat(d, issue_type, cid, rec["created_at"], now.strftime("%Y-%m"))
    _log(f"create_complaint {cid} issue={issue_type} recurring={is_recurring}")
    return {"ok": True, "complaint_id": cid, "is_recurring": is_recurring,
            "deadline": rec["deadline"]}


def send_message(chat_id, content="", complaint_id=None, at_name=None, purpose="notify",
                 skip_chat_check=False):
    """发消息。purpose: notify/reminder/escalate/ask/final/feedback_invalid。

    对客硬门禁：
    - notify：只发配置中本单问题类别的标准受理话术（已收到/正在核实），
      自动把本单详情私聊给责任部门负责人，内容与工单强绑定；
    - final：仅在本单负责人真实私聊反馈三要素已校验落库(feedback_ok)后可用，
      且必须发回本单原客户群；正文由 build_final_reply 基于本单原文+真实反馈生成；
    - 内部催办/升级/反馈提醒绝不发到客户群。
    skip_chat_check: 内部使用——发给管理员的单聊 userid 不在群白名单内时跳过校验。
    """
    if not skip_chat_check:
        _check_allowed_chat(chat_id)
    group_ids = {g["chat_id"] for g in STATE.get_groups(enabled_only=False)}

    # 内部消息严禁发到任何客户群
    if purpose in ("reminder", "escalate", "feedback_invalid") and chat_id in group_ids:
        return {"ok": False, "error": "internal_message_forbidden_in_customer_group"}

    # 关联工单：notify/final 必须明确绑定本单，杜绝串台与兜底错配
    if purpose == "final" and not complaint_id:
        return {"ok": False, "error": "complaint_id_required_for_final"}
    if purpose == "notify" and not complaint_id:
        rows = STATE.query_all(
            "SELECT complaint_id FROM complaints WHERE status='pending' AND source_chat_id=? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 2", (chat_id,))
        if len(rows) == 1:
            complaint_id = rows[0]["complaint_id"]
        else:
            return {"ok": False, "error": "complaint_id_required_for_notify"}
    c = STATE.get_complaint(complaint_id) if complaint_id else None
    if complaint_id and not c:
        return {"ok": False, "error": "complaint_not_found"}

    if purpose == "notify":
        if not c:
            return {"ok": False, "error": "complaint_not_found"}
        if c.get("status") not in ("pending", "notified"):
            return {"ok": False, "error": "invalid_state_for_notify", "status": c.get("status")}
        # 客户群只发本单问题类别对应的标准受理答复，忽略模型自拟内容
        content = std_reply_for(c.get("issue_type"))
        if not at_name:
            at_name = c.get("sender_name") or None
    elif purpose == "final":
        if not c:
            return {"ok": False, "error": "complaint_not_found"}
        if c.get("customer_replied"):
            return {"ok": True, "skipped": "already_replied", "complaint_id": complaint_id}
        if c.get("status") != "feedback_ok":
            return {"ok": False, "error": "final_requires_feedback_ok",
                    "status": c.get("status"),
                    "detail": "必须等负责人真实私聊反馈三要素校验落库后才能对客回复"}
        if not (c.get("feedback_msg_id") or "").strip() or not (c.get("feedback_raw") or "").strip():
            return {"ok": False, "error": "final_requires_verified_feedback",
                    "detail": "缺少负责人私聊反馈来源留痕，禁止对客回复"}
        if not c.get("notified_at") or not c.get("notified_msg_pk"):
            return {"ok": False, "error": "final_requires_notify_record",
                    "detail": "缺少负责人通知发送记录，无法确认反馈发生在通知之后"}
        _fb_row, fb_err = _resolve_feedback_message(
            c, c.get("root_cause"), c.get("solution"), c.get("owner_dept"),
            c.get("feedback_msg_id"))
        if fb_err:
            return {"ok": False, "error": "final_requires_verified_feedback",
                    "detail": fb_err}
        if chat_id != c.get("source_chat_id"):
            return {"ok": False, "error": "final_chat_mismatch",
                    "detail": "最终回复只能发回本单原客户群"}
        built = build_final_reply(complaint_id)
        if not built.get("ok"):
            return {"ok": False, "error": "final_reply_build_failed",
                    "detail": built.get("error")}
        content = built["content"]
        if not at_name:
            at_name = c.get("sender_name") or None

    safety = CFG.get("safety", {})
    gate = {
        "notify": "auto_send_notify", "reminder": "auto_send_reminder",
        "escalate": "auto_escalate", "final": "auto_customer_reply"
    }.get(purpose)
    if gate and not safety.get(gate, True):
        key = _idem_key("pending_" + purpose, complaint_id, content)
        if not STATE.action_exists(key):
            STATE.insert_action(key, "pending_confirm", complaint_id, chat_id, content,
                                {"reason": "waiting_human_confirmation"})
        _log(f"[PENDING CONFIRM] {purpose} -> {chat_id}: {content[:80]}")
        return {"ok": False, "error": "pending_human_confirmation", "purpose": purpose}

    key = _idem_key("send_" + purpose, complaint_id, content)
    if STATE.action_exists(key):
        result = {"ok": True, "skipped": "duplicate"}
        if purpose == "notify" and c:
            # 重试场景：客户群标准答复已发过，但负责人私聊可能部分失败，幂等补齐
            forwarded_retry = _forward_to_owners(c)
            result["forwarded_owners"] = forwarded_retry
            if forwarded_retry and any(
                    x.get("status") in ("sent", "duplicate") for x in forwarded_retry):
                _mark_owner_notified(complaint_id, c, forwarded_retry)
            elif c.get("status") == "pending":
                STATE.update_complaint(complaint_id, {"status": "notified"})
        return result

    # @成员：一律用纯文本 @姓名（本 CLI 通道不渲染 <@userid>，会显示成一串代码）。
    # notify/final 默认 @客诉发送人（客户本人）。
    try:
        result = wecom.send_text(chat_id, content, at_name=at_name)
    except wecom.AuthorizationExpired:
        _log("[FATAL] 授权过期，发送中止")
        return {"ok": False, "error": "authorization_expired"}
    except Exception as e:
        _log(f"[ERROR] send failed: {e}")
        return {"ok": False, "error": str(e)[:200]}

    STATE.insert_action(key, "send_" + purpose, complaint_id, chat_id, content, result)
    STATE.insert_message(hashlib.md5((content + datetime.now().strftime("%Y%m%d%H%M%S"))
                                     .encode("utf-8")).hexdigest(),
                         chat_id, "outbound", "robot", "text", content,
                         STATE.now(), complaint_id)
    _log(f"send {purpose} -> {chat_id} ok")

    forwarded = []
    if purpose == "notify" and c:
        # 通知阶段：把本单详情私聊转发给每个责任部门的负责人（企业微信单聊 userid）
        forwarded = _forward_to_owners(c)
        # 通知真实发出后记录通知时间/消息快照，并推进 pending -> notified；
        # 后续反馈必须晚于该通知快照，避免通知前旧消息或回显被当成反馈。
        if forwarded and any(x.get("status") in ("sent", "duplicate") for x in forwarded):
            _mark_owner_notified(complaint_id, c, forwarded)
        elif c.get("status") == "pending":
            STATE.update_complaint(complaint_id, {"status": "notified"})
    elif purpose == "final" and c:
        # 最终对客回复发出即留痕：状态仍为 feedback_ok，随后由 update_complaint(closed) 闭环
        STATE.update_complaint(complaint_id, {"customer_replied": 1, "reply_content": content})

    return {"ok": True, "purpose": purpose, "forwarded_owners": forwarded}


def _owner_targets(complaint):
    """返回该工单责任部门对应的负责人列表 [(dept, userid, name)]（按 userid 去重）。"""
    depts = json.loads(complaint.get("responsible_depts") or "[]")
    owner_map = {}
    for d in CFG.get("departments", []):
        uid = d.get("owner_userid")
        if uid:
            owner_map[d["dept_name"]] = {"userid": uid, "name": d.get("owner_name") or ""}
    out, seen = [], set()
    for dept in depts:
        owner = owner_map.get(dept)
        if not owner or owner["userid"] in seen:
            continue
        seen.add(owner["userid"])
        out.append((dept, owner["userid"], owner["name"]))
    return out


def _forward_to_owners(complaint):
    """按客诉的责任部门，把客诉详情私聊给对应负责人 userid。

    返回转发结果列表（每个负责人一条）。幂等：按 complaint_id + userid 去重。
    """
    targets = _owner_targets(complaint)
    results = []
    # 私聊内容基于该工单自身原文、明确客户+问题，并经大模型优化；
    # 与工单强绑定，杜绝把别的客诉内容发给责任人。
    body = build_owner_notice(complaint)
    notice_hash = hashlib.md5(body.encode("utf-8")).hexdigest()
    for dept, uid, name in targets:
        key = _idem_key("forward_owner", complaint["complaint_id"], uid)
        if STATE.action_exists(key):
            results.append({"dept": dept, "owner": name, "status": "duplicate",
                            "notice_hash": notice_hash})
            continue
        try:
            # 单聊：chat_id 直接传负责人 userid；纯文本含姓名，不拼 userid
            res = wecom.send_text(uid, body)
            STATE.insert_action(key, "forward_owner", complaint["complaint_id"], uid, body, res)
            # 记录 outbound 私聊消息：下一轮拉取私聊时用于识别自身通知回显，避免误当反馈
            STATE.insert_message(
                hashlib.md5(("forward_owner|" + complaint["complaint_id"] + "|" + uid + "|"
                             + datetime.now().strftime("%Y%m%d%H%M%S%f")).encode("utf-8")).hexdigest(),
                uid, "outbound", "robot", "text", body, STATE.now(),
                complaint["complaint_id"])
            _log(f"forward_owner {dept}/{name} -> {uid[:12]} ok")
            results.append({"dept": dept, "owner": name, "status": "sent",
                            "notice_hash": notice_hash})
        except Exception as e:
            _log(f"[ERROR] forward_owner {dept} failed: {str(e)[:120]}")
            results.append({"dept": dept, "owner": name, "status": "failed",
                            "error": str(e)[:120]})
    return results


def _mark_owner_notified(complaint_id, complaint, forwarded):
    """记录负责人通知已真实发出：通知时间、通知正文指纹、消息表快照。

    notified_msg_pk 是通知发出后 messages 表的最大 msg_pk：后续负责人私聊
    反馈必须写入为更晚的 msg_pk，确保反馈确实发生在通知之后，而不是旧消息
    或机器人自身通知的回显。
    """
    already = complaint.get("notified_at") and complaint.get("notified_msg_pk")
    if already:
        if complaint.get("status") == "pending":
            STATE.update_complaint(complaint_id, {"status": "notified"})
        return
    max_pk = STATE.query_one("SELECT COALESCE(MAX(msg_pk),0) pk FROM messages")["pk"]
    digest = ""
    for x in forwarded or []:
        if x.get("notice_hash"):
            digest = x["notice_hash"]
            break
    updates = {
        "notified_at": STATE.now(),
        "notified_msg_pk": int(max_pk or 0),
        "notified_msg_id": digest,
    }
    if complaint.get("status") == "pending":
        updates["status"] = "notified"
    STATE.update_complaint(complaint_id, updates)


_SYSTEM_NOTICE_MARKERS = (
    "【客诉处理通知】", "【反馈待补充】", "【客诉升级】", "【客诉催办】",
    "请直接回复本单聊提交反馈",
)
_FEEDBACK_PLACEHOLDERS = {
    "原因", "方案", "解决方案", "主责", "主责部门", "负责部门", "处理方案",
    "问题原因", "反馈", "处理结果", "无", "暂无", "待补充", "未知", "不详", "待定",
}


def _norm_nospace(s):
    return re.sub(r"\s+", "", s or "")


def norm_chat_text(text):
    """标准化消息文本：去掉@前缀与空白，用于识别机器人自身消息回显。"""
    s = re.sub(r"^@\S+\s+", "", (text or "").strip())
    return re.sub(r"\s+", "", s)


def is_outbound_echo(chat_id, content):
    """判断一条消息是否与本会话已记录的外发消息（机器人通知/催办等）同文。

    企微 CLI 拉私聊消息时，机器人自己发出的消息也会回显，且没有方向字段；
    只要与本地 outbound 记录文本一致，就绝不能当作负责人反馈。
    """
    t = norm_chat_text(content)
    if not t:
        return False
    rows = STATE.query_all(
        "SELECT content FROM messages WHERE chat_id=? AND direction='outbound' "
        "ORDER BY msg_pk DESC LIMIT 300", (chat_id,))
    return any(norm_chat_text(r.get("content")) == t for r in rows)


def _looks_like_system_notice(content):
    text = content or ""
    return any(m in text for m in _SYSTEM_NOTICE_MARKERS)


def _valid_feedback_element(value):
    v = _norm_nospace(value)
    return len(v) >= 2 and v not in _FEEDBACK_PLACEHOLDERS


def _resolve_feedback_message(c, root_cause, solution, owner_dept, feedback_msg_id=None):
    """回查负责人真实私聊消息，校验三要素逐字来自该消息原文。

    只认该工单责任部门负责人的私聊入站文本消息，且必须：
    - 显式指定 feedback_msg_id；
    - 写入时间晚于本单负责人通知（msg_pk / send_time 双重校验）；
    - 不是机器人自身通知/催办/提醒的回显或系统模板文案；
    - 三要素非占位词且逐字出现在该消息原文中；
    - 同一条反馈消息不能被两张工单重复使用。
    """
    targets = _owner_targets(c)
    if not targets:
        return None, "no_owner_configured"
    uids = list(dict.fromkeys(uid for _, uid, _ in targets))
    if not (feedback_msg_id or "").strip():
        return None, "feedback_msg_id_required"

    row = STATE.query_one("SELECT * FROM messages WHERE msg_id=?", (feedback_msg_id,))
    if not row:
        return None, "feedback_source_message_not_found"
    if (row.get("chat_id") not in uids or row.get("direction") != "inbound"
            or row.get("msg_type") != "text"):
        return None, "feedback_not_from_owner_private_message"
    if is_outbound_echo(row.get("chat_id"), row.get("content")):
        return None, "feedback_is_robot_echo"
    if _looks_like_system_notice(row.get("content")):
        return None, "feedback_is_system_notice"

    if not c.get("notified_at") or not c.get("notified_msg_pk"):
        return None, "notify_not_recorded"
    if int(row.get("msg_pk") or 0) <= int(c.get("notified_msg_pk") or 0):
        return None, "feedback_before_notify"
    if (row.get("send_time") or "") < (c.get("notified_at") or ""):
        return None, "feedback_before_notify"

    dup = STATE.query_one(
        "SELECT complaint_id FROM complaints WHERE feedback_msg_id=? AND complaint_id<>?",
        (feedback_msg_id, c.get("complaint_id")))
    if dup:
        return None, "feedback_msg_already_used"

    norm = _norm_nospace(row.get("content"))
    for part in (root_cause, solution, owner_dept):
        if not _valid_feedback_element(part):
            return None, "feedback_element_invalid"
        p = _norm_nospace((part or "").strip())
        if p not in norm:
            return None, "feedback_elements_not_verbatim"
    return row, None


def update_complaint(complaint_id, status=None, root_cause=None, solution=None,
                     owner_dept=None, feedback_msg_id=None, responsible_depts=None):
    c = STATE.get_complaint(complaint_id)
    if not c:
        return {"ok": False, "error": "complaint_not_found"}

    valid = {"pending", "notified", "awaiting_reply", "feedback_ok", "reminded",
             "escalated", "closed", "invalid"}
    if status and status not in valid:
        return {"ok": False, "error": "invalid_status"}

    # 三要素只能通过负责人真实私聊反馈校验写入，杜绝模型凭空填原因/方案/主责
    if any(v is not None for v in (root_cause, solution, owner_dept)) and status != "feedback_ok":
        return {"ok": False, "error": "feedback_fields_require_feedback_ok",
                "detail": "原因/方案/主责只能随 status=feedback_ok 且校验负责人私聊原文后写入"}

    # 防止"未通知却标记已通知"：若通知被安全开关拦截，保留 pending
    if status == "notified":
        pending = STATE.query_one(
            "SELECT 1 FROM actions WHERE complaint_id=? AND tool_name='pending_confirm' AND created_at>=? LIMIT 1",
            (complaint_id, c["created_at"]))
        if pending:
            return {"ok": False, "error": "notify_pending_confirmation",
                    "detail": "通知尚未发出，状态保持 pending"}

    updates = {}
    for k, v in [("status", status)]:
        if v is not None:
            updates[k] = v
    if responsible_depts is not None:
        updates["responsible_depts"] = json.dumps(responsible_depts, ensure_ascii=False)

    if status == "feedback_ok":
        if c.get("status") == "feedback_ok" and (c.get("feedback_raw") or "").strip():
            return {"ok": True, "skipped": "already_feedback_ok"}
        if c.get("status") not in ("notified", "reminded"):
            return {"ok": False, "error": "invalid_state_for_feedback",
                    "status": c.get("status"),
                    "detail": "负责人通知已发出(notified/reminded)后才能提交反馈"}
        if not (feedback_msg_id or "").strip():
            return {"ok": False, "error": "feedback_msg_id_required",
                    "detail": "必须显式传入负责人私聊入站消息的 feedback_msg_id"}
        rc = (root_cause or "").strip()
        sl = (solution or "").strip()
        od = (owner_dept or "").strip()
        missing = [name for name, val in (("原因", rc), ("方案", sl), ("主责", od)) if not val]
        if missing:
            return {"ok": False, "error": "missing_feedback_elements", "missing": missing}
        row, err = _resolve_feedback_message(c, rc, sl, od, feedback_msg_id)
        if err:
            return {"ok": False, "error": err,
                    "detail": "三要素必须逐字来自负责人通知后的私聊入站原文；请核对 feedback_msg_id"}
        updates.update({
            "root_cause": rc, "solution": sl, "owner_dept": od,
            "feedback_raw": row.get("content") or "",
            "feedback_msg_id": row.get("msg_id") or "",
            "feedback_ok_at": STATE.now(),
        })
    elif status == "closed":
        if c.get("status") == "closed":
            return {"ok": True, "skipped": "already_closed"}
        if c.get("status") != "feedback_ok":
            return {"ok": False, "error": "invalid_state_for_close", "status": c.get("status")}
        if not c.get("customer_replied") or not (c.get("reply_content") or "").strip():
            return {"ok": False, "error": "final_reply_not_sent_before_close",
                    "detail": "必须先成功发送对客最终回复(send_message final)，才能闭环"}
        updates["closed_at"] = STATE.now()

    STATE.update_complaint(complaint_id, updates)
    _log(f"update_complaint {complaint_id} {list(updates.keys())}")
    return {"ok": True, "updated": list(updates.keys())}


def mark_feedback_invalid(complaint_id, missing):
    """反馈缺三要素：私聊负责人在原单聊中补充（绝不发到客户群）。"""
    c = STATE.get_complaint(complaint_id)
    if not c:
        return {"ok": False, "error": "complaint_not_found"}
    if isinstance(missing, str):
        missing = [missing]
    safe = [m for m in missing if m in ("原因", "方案", "主责")]
    targets = _owner_targets(c)
    if not targets:
        _log(f"[WARN] mark_feedback_invalid {complaint_id} 无可用负责人 userid，未发送")
        return {"ok": True, "missing": safe, "notified": False, "reason": "no_owner_userid"}
    results = []
    notified = False
    for dept, uid, name in targets:
        content = (f"【反馈待补充】\n"
                   f"您提交的反馈还缺少：{'、'.join(safe)}。\n"
                   f"请直接回复本单聊补充：问题出在哪里、怎么处理、由哪个部门负责。")
        res = send_message(uid, content, complaint_id, purpose="feedback_invalid",
                           skip_chat_check=True)
        key = _idem_key("invalid_feedback", complaint_id, uid + content)
        if not STATE.action_exists(key):
            STATE.insert_action(key, "mark_feedback_invalid", complaint_id, uid, content, res)
        ok = bool(res.get("ok"))
        notified = notified or ok
        results.append({"dept": dept, "owner": name, "sent": ok})
    return {"ok": True, "missing": safe, "notified": notified, "targets": results}


def escalate(complaint_id, reason):
    c = STATE.get_complaint(complaint_id)
    if not c:
        return {"ok": False, "error": "complaint_not_found"}
    if c["status"] not in ("notified", "reminded", "feedback_ok"):
        return {"ok": False, "error": "invalid_state_for_escalation", "status": c["status"]}
    admin = (CFG.get("admin") or {}).get("owner_name")
    if not admin:
        _log(f"[WARN] 未配置管理员，升级仅记日志: {complaint_id} {reason}")
        STATE.update_complaint(complaint_id, {"status": "escalated", "note": reason})
        return {"ok": True, "escalated": False, "reason": "admin_not_configured"}
    uid = wecom.resolve_userid(admin)
    if not uid:
        return {"ok": False, "error": "admin_userid_not_found"}
    content = f"【客诉升级】有客诉超时未有效处理。\n原因：{reason}\n问题类型：{c['issue_type']}\n请管理员介入。"
    result = send_message(uid, content, complaint_id, purpose="escalate", skip_chat_check=True)
    STATE.update_complaint(complaint_id, {"status": "escalated", "note": reason})
    return {"ok": result.get("ok", False), "escalated": True}


def ask_sender(chat_id, sender_name, question, complaint_id=None):
    """不确定是否客诉时，@发送者追问。不改状态（下轮依回复判断）。"""
    _check_allowed_chat(chat_id)
    content = f"@{sender_name} {question}"
    key = _idem_key("ask_sender", complaint_id or "", content)
    if STATE.action_exists(key):
        return {"ok": True, "skipped": "duplicate"}
    try:
        result = wecom.send_text(chat_id, content, None)
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
    STATE.insert_action(key, "ask_sender", complaint_id, chat_id, content, result)
    _log(f"ask_sender -> {chat_id} @{sender_name}")
    return {"ok": True}


def generate_report(day=None):
    """生成当日客诉统计 md（统计由代码完成，符合需求）。

    只统计当天处理的客诉，字段：今日客诉总数、各类型数量、已处理/未处理数。
    """
    day = day or datetime.now().strftime("%Y-%m-%d")
    rows = STATE.query_all("SELECT * FROM complaints WHERE created_at LIKE ?", (day + "%",))
    total = len(rows)
    closed = sum(1 for r in rows if r["status"] == "closed")
    pending = total - closed

    # 按问题类型统计：总数 / 已处理 / 未处理
    by_issue = {}
    for r in rows:
        it = r["issue_type"] or "未分类"
        by_issue.setdefault(it, [0, 0, 0])
        by_issue[it][0] += 1
        by_issue[it][1 if r["status"] == "closed" else 2] += 1

    lines = [f"# 客诉当日统计 · {day}", "",
             f"> 生成时间：{STATE.now()}　｜　统计范围：当日新建客诉", "",
             "## 一、今日总览", "",
             "| 指标 | 数量 | 占比 |", "|---|---|---|",
             f"| 今日客诉总数 | {total} | 100% |",
             f"| 已处理 | {closed} | {(closed/total*100 if total else 0):.1f}% |",
             f"| 暂时未处理 | {pending} | {(pending/total*100 if total else 0):.1f}% |", "",
             "## 二、各类型客诉统计", "",
             "| 问题类型 | 今日数量 | 已处理 | 暂时未处理 |", "|---|---|---|---|"]
    for it, v in sorted(by_issue.items(), key=lambda x: -x[1][0]):
        lines.append(f"| {it} | {v[0]} | {v[1]} | {v[2]} |")
    if not by_issue:
        lines.append("| — | 0 | 0 | 0 |")

    path = Path(CFG["report_dir"]) / f"客诉当日统计_{day}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    _log(f"generate_report(day) {day} total={total} closed={closed} pending={pending}")
    return {"ok": True, "path": str(path), "date": day, "total": total,
            "closed": closed, "pending": pending, "by_issue": by_issue}


# ============ 工具注册表 ============
TOOLS = {
    "get_new_messages": get_new_messages,
    "get_complaint": get_complaint,
    "query_similar": query_similar,
    "search_contact": search_contact,
    "create_complaint": create_complaint,
    "send_message": send_message,
    "update_complaint": update_complaint,
    "mark_feedback_invalid": mark_feedback_invalid,
    "escalate": escalate,
    "ask_sender": ask_sender,
    "generate_report": generate_report,
}


def execute(name, arguments):
    if name not in TOOLS:
        return {"ok": False, "error": "unknown_tool", "name": name}
    try:
        return TOOLS[name](**arguments)
    except TypeError as e:
        return {"ok": False, "error": "invalid_arguments", "detail": str(e)[:200]}
    except ToolError as e:
        return {"ok": False, "error": "tool_error", "detail": str(e)[:200]}
    except Exception as e:
        _log(f"[ERROR] tool {name} exception: {e}")
        return {"ok": False, "error": "exception", "detail": str(e)[:200]}
