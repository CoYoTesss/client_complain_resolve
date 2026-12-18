# -*- coding: utf-8 -*-
"""负责人私聊反馈链路回归测试。

验证修复目标：
1. 负责人反馈只从「负责人私聊」读取，不再依赖/出现在客户群；
2. 群内客户消息与私聊反馈严格分流：owner_feedback_messages 不会建客诉；
3. 机器人自己的私聊通知回显会被识别跳过，不会误当反馈；
4. 反馈缺三要素只私聊负责人补充，绝不发客户群；
5. 真实模型基于私聊三要素反馈完成 feedback_ok / 对客回复 / 闭环。

全程发送 mock + 独立测试库，不污染生产数据，不真实发消息。
"""
import os
import sys
import json
import copy
from pathlib import Path
from datetime import datetime, timedelta

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

import config as cfgmod
CFG = copy.deepcopy(cfgmod.load_config())
TEST_DB = str(BASE / "test_private_feedback.db")
if os.path.exists(TEST_DB):
    os.remove(TEST_DB)
CFG["db_path"] = TEST_DB
CFG["report_dir"] = str(BASE / "_test_reports")
CFG["media_dir"] = str(BASE / "media")
CFG["log_dir"] = str(BASE / "logs")
for d in (CFG["report_dir"], CFG["media_dir"], CFG["log_dir"]):
    os.makedirs(d, exist_ok=True)

OWNER_UID = "OWNER_PRIVATE_UID"
GUARD_CHAT = "GUARD_PRIVATE_CHAT"
for d in CFG["departments"]:
    d["owner_userid"] = OWNER_UID
    if not d.get("owner_name"):
        d["owner_name"] = "冯启阳"

import state as statemod
import wecom
import tools
import llm
import core

st = statemod.State(TEST_DB)
st.seed_reference(CFG)
st.upsert_group(GUARD_CHAT, "测试群3", "客户甲")
for m in (tools, llm, core):
    m.CFG = CFG
    m.STATE = st
tools.ISSUE_TYPES = list(CFG["issue_keywords"].keys())

SENT = []

def fake_send_text(chat_id, content, at_userid=None, at_name=None):
    SENT.append({"to": chat_id, "content": content, "at_name": at_name})
    return {"errcode": 0, "errmsg": "ok", "mock": True}

wecom.send_text = fake_send_text
wecom.send_markdown = lambda c, t: {"errcode": 0, "mock": True}

# 受控的“企微消息列表” mock：按 chat_id 返回预置消息
MAILBOX = {GUARD_CHAT: [], OWNER_UID: []}

def fake_list_messages(chat_id, begin_time, end_time=None, page_count=5):
    return [m for m in MAILBOX.get(chat_id, []) if m.get("send_time", "") >= begin_time]

wecom.list_messages = fake_list_messages

R = []

def check(name, ok, detail=""):
    R.append((name, bool(ok)))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))

def now(offset_sec=0):
    return (datetime.now() + timedelta(seconds=offset_sec)).strftime("%Y-%m-%d %H:%M:%S")

print("=" * 72)
print("负责人私聊反馈链路测试（发送 mock，独立库）")
print("=" * 72)

# ---------- 1. 建单并通知：客户群通知 + 私聊负责人 ----------
r = tools.create_complaint(
    "今天送的白菜订单12颗实际只到10颗，少了2颗，要求补发",
    "数量短缺", GUARD_CHAT, "客户甲", source_msg_id="PF-SRC-001")
check("建单成功", r.get("ok"), str(r))
cid = r.get("complaint_id", "")
complaint = st.get_complaint(cid)
check("分类=数量短缺", complaint["issue_type"] == "数量短缺", complaint["issue_type"])

SENT.clear()
nr = tools.send_message(GUARD_CHAT, "", complaint_id=cid, purpose="notify")
check("notify 发送成功并推进到 notified", nr.get("ok") and st.get_complaint(cid)["status"] == "notified", str(nr))
group_sent = [s for s in SENT if s["to"] == GUARD_CHAT]
dm_sent = [s for s in SENT if s["to"] == OWNER_UID]
check("客户群只发对客通知(只有1条)", len(group_sent) == 1, str([(s['to'], s['content'][:24]) for s in SENT]))
check("@ 为真实姓名", group_sent and group_sent[0]["at_name"] == "客户甲", str(group_sent))
notify_content = group_sent[0]["content"] if group_sent else ""
check("客户群标准受理答复=本类别配置话术(仅已收到/正在核实，无结论)",
      notify_content == tools.std_reply_for("数量短缺") == CFG["std_replies"]["数量短缺"]
      and not any(w in notify_content for w in ["补发", "方案", "原因", "仓储", "退款", "赔偿"]),
      notify_content)
check("内容留空也被后端替换为标准受理话术(不采用模型自拟)",
      notify_content.strip() != "", notify_content)
check("负责人通知走私聊", len(dm_sent) == 1, f"{len(dm_sent)} 条")
owner_notice = dm_sent[0]["content"] if dm_sent else ""
check("负责人通知明确要求直接回复本单聊",
      "直接回复本单聊" in owner_notice and "无需在客户群回复" in owner_notice
      and "反馈待补充" not in owner_notice, owner_notice[-90:])
check("客户群通知不含内部工单/反馈字样",
      all("负责人反馈" not in s["content"] and "主责部门" not in s["content"] for s in group_sent),
      str([s["content"][:50] for s in group_sent]))
# 私聊转发应写入 outbound 消息，供后续回显识别
out_private = st.query_all(
    "SELECT * FROM messages WHERE chat_id=? AND direction='outbound'", (OWNER_UID,))
check("私聊转发写入 outbound 记录", len(out_private) >= 1, f"{len(out_private)} 条")

# ---------- 2. 私聊反馈感知：不依赖群聊，跳过回显 ----------
# 初始化私聊游标到 10 分钟前，便于拉取刚到的新反馈
st.ensure_private_cursor(OWNER_UID, "冯启阳",
                         start_time=(datetime.now() - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S"))

# 模拟：1) 群内通知被回显成客户消息；2) 私聊通知被回显；3) 负责人真实私聊反馈
MAILBOX[GUARD_CHAT] = [{
    "msg_id": None, "send_time": now(1), "msg_type": "text", "user_name": "客户甲",
    "text": {"content": "@客户甲 " + notify_content},
}]
feedback_text = (f"【工单 {cid} 反馈】\n"
                 f"原因：白菜分拣漏装2颗，未拆箱复核。\n"
                 f"方案：今日18点前补发2颗白菜并电话告知客户。\n"
                 f"主责：仓储分拣部。")
MAILBOX[OWNER_UID] = [
    {"msg_id": None, "send_time": now(2), "msg_type": "text", "user_name": "冯启阳",
     "text": {"content": owner_notice}},  # 机器人自己私聊通知的回显
    {"msg_id": None, "send_time": now(3), "msg_type": "text", "user_name": "冯启阳",
     "text": {"content": feedback_text}},  # 负责人真实反馈（私聊）
]

SENT.clear()
obs = core.perceive()
owner_msg_id = obs.owner_messages[0]["msg_id"] if obs.owner_messages else ""
check("群内自身通知回显被跳过(new_messages=0)", len(obs.new_messages) == 0,
      f"new={len(obs.new_messages)}")
check("私聊通知回显被跳过，只识别到负责人真实反馈",
      len(obs.owner_messages) == 1 and obs.owner_messages[0]["content"] == feedback_text,
      f"owner_msgs={len(obs.owner_messages)}")
check("反馈感知来源标记为 private 且归属负责人",
      obs.owner_messages and obs.owner_messages[0]["chat_type"] == "private"
      and obs.owner_messages[0]["owner"] == "冯启阳"
      and obs.owner_messages[0]["chat_id"] == OWNER_UID,
      str(obs.owner_messages[:1])[:160])

ctx = json.loads(core.build_context(obs))
check("上下文含 owner_feedback_messages 且独立于 new_messages",
      len(ctx.get("owner_feedback_messages", [])) == 1 and len(ctx.get("new_messages", [])) == 0,
      f"owner={len(ctx.get('owner_feedback_messages', []))} group={len(ctx.get('new_messages', []))}")
check("上下文不把私聊反馈当成客户客诉",
      not any("反馈" in str(m.get("content", "")) for m in ctx.get("new_messages", [])),
      str([m.get("content", "")[:20] for m in ctx.get("new_messages", [])]))

# 游标应已推进，再次感知同一批消息不会重复产出
cur = st.get_private_cursor(OWNER_UID)
check("私聊游标推进到最新消息时间", cur and cur["last_cursor_time"] >= MAILBOX[OWNER_UID][1]["send_time"],
      str(cur))
obs_again = core.perceive()
check("重复感知不重复处理(幂等)", len(obs_again.owner_messages) == 0 and len(obs_again.new_messages) == 0,
      f"owner={len(obs_again.owner_messages)} group={len(obs_again.new_messages)}")
# 整个感知过程不应产生任何对外发送（尤其不能把反馈发到群）
check("感知阶段未向客户群发送任何反馈内容",
      not any(s["to"] == GUARD_CHAT for s in SENT), str([(s['to'], s['content'][:20]) for s in SENT]))

# ---------- 3. 缺要素反馈：只私聊负责人 ----------
SENT.clear()
mr = tools.mark_feedback_invalid(cid, ["原因", "主责"])
check("缺要素提醒只私聊负责人、不发客户群",
      mr.get("ok") and len(SENT) >= 1 and all(s["to"] == OWNER_UID for s in SENT),
      str([(s['to'], s['content'][:24]) for s in SENT]))
check("缺要素提醒内容包括缺失项与私聊回复指引",
      any("原因" in s["content"] and "主责" in s["content"] and "本单聊" in s["content"] for s in SENT),
      " || ".join(s["content"][:60] for s in SENT))

# ---------- 4. 真实模型：私聊三要素反馈 → feedback_ok → 对客 → 闭环 ----------
SENT.clear()
context = json.dumps({
    "current_time": st.now(),
    "new_messages": [],
    "owner_feedback_messages": [{
        "msg_id": owner_msg_id, "chat_id": OWNER_UID, "owner": "冯启阳",
        "depts": ["仓储分拣", "配送"], "chat_type": "private",
        "content": feedback_text, "time": st.now(),
        "pending_complaints": [{
            "id": cid, "issue_type": "数量短缺", "summary": "白菜少2颗",
            "depts": ["仓储分拣", "配送"], "deadline": complaint["deadline"],
        }],
    }],
    "pending_reminder": [], "pending_escalation": [], "awaiting_reply": [],
    "open_complaints": [{
        "id": cid, "status": "notified", "issue_type": "数量短缺",
        "depts": ["仓储分拣", "配送"],
        "summary": "白菜少2颗", "deadline": complaint["deadline"],
    }],
    "issue_types": list(CFG.get("issue_keywords", {}).keys()),
    "departments": [{"dept": d["dept_name"], "owner": d.get("owner_name"),
                     "issues": d.get("issue_types", [])} for d in CFG.get("departments", [])],
    "std_replies": CFG.get("std_replies", {}), "errors": [],
}, ensure_ascii=False)

outcome = core.react_loop(context)
c2 = st.get_complaint(cid)
check("真实模型将私聊三要素反馈落库(feedback_ok/closed)",
      c2["status"] in ("feedback_ok", "closed")
      and (c2.get("root_cause") or "").strip() and (c2.get("solution") or "").strip()
      and (c2.get("owner_dept") or "").strip(),
      f"status={c2['status']} cause={c2.get('root_cause')} solution={c2.get('solution')} dept={c2.get('owner_dept')}")
check("未为私聊反馈误建新客诉单",
      st.query_one("SELECT COUNT(*) n FROM complaints")["n"] == 1,
      f"complaints={st.query_one('SELECT COUNT(*) n FROM complaints')['n']}")
group_after = [s for s in SENT if s["to"] == GUARD_CHAT]
check("对客最终回复只发客户群且不含内部三要素标题",
      c2["status"] == "closed" and len(group_after) >= 1
      and all("负责人反馈" not in s["content"] and "主责部门：" not in s["content"] for s in group_after),
      f"status={c2['status']} group_sent={len(group_after)}")
check("反馈原文与来源私聊消息ID已留痕",
      c2.get("feedback_raw") == feedback_text and c2.get("feedback_msg_id") == owner_msg_id,
      f"raw={str(c2.get('feedback_raw'))[:40]!r} msg_id={c2.get('feedback_msg_id')}")
final_msgs = [s for s in group_after if s["content"] != notify_content]
final_text = final_msgs[-1]["content"] if final_msgs else ""
check("最终回复仅基于本单真实反馈(含原因/方案/主责事实)",
      all(w in final_text for w in ["补发", "仓储"]) and ("漏装" in final_text or "分拣" in final_text),
      final_text[:180])
check("最终回复不含工单编号/内部标题/历史检索痕迹",
      not any(w in final_text for w in ["CS-", "工单", "【", "负责人反馈", "主责部门", "历史客诉", "复发"]),
      final_text[:180])
check("闭环后回复已留痕", bool(c2.get("reply_content")), str(c2.get("reply_content"))[:100])
check("全过程未把反馈工单内容发到客户群",
      not any("负责人反馈" in s["content"] or "【工单" in s["content"] or "【客诉处理通知" in s["content"]
              for s in SENT if s["to"] == GUARD_CHAT),
      str([s["content"][:30] for s in SENT if s["to"] == GUARD_CHAT]))

print("=" * 72)
fp = [n for n, ok in R if not ok]
print(f"总计 {len(R)} 项：通过 {len(R)-len(fp)}，失败 {len(fp)}")
if fp:
    print("失败项：", fp)
print("=" * 72)
sys.exit(1 if fp else 0)
