# -*- coding: utf-8 -*-
"""负责人反馈门禁专项测试（离线 mock，独立测试库）。

重点验证：
1. 通知后没有负责人主动回复：状态保持 notified，不得 feedback_ok/final/closed；
2. 机器人通知回显（含换行差异、超过 300 秒）不得被当负责人反馈；
3. 系统模板/催办消息不得当反馈；
4. 用通知占位词（原因/解决方案/主责部门）冒充三要素被拒；
5. 通知前旧消息不能作为反馈；
6. 同一条反馈消息不能被两张工单复用；
7. 通知后的真实负责人私聊三要素反馈可通过，并可完成 final/closed。
"""
import copy
import json
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

import config as cfgmod
CFG = copy.deepcopy(cfgmod.load_config())
TEST_DB = str(BASE / "test_feedback_gate.db")
if os.path.exists(TEST_DB):
    os.remove(TEST_DB)
CFG["db_path"] = TEST_DB
CFG["report_dir"] = str(BASE / "_test_reports")
CFG["media_dir"] = str(BASE / "media")
CFG["log_dir"] = str(BASE / "logs")
for d in (CFG["report_dir"], CFG["media_dir"], CFG["log_dir"]):
    os.makedirs(d, exist_ok=True)

OWNER_UID = "GATE_OWNER_UID"
GUARD_CHAT = "GATE_GUARD_CHAT"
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
st.upsert_group(GUARD_CHAT, "门禁测试群", "客户甲")
for m in (tools, llm, core):
    m.CFG = CFG
    m.STATE = st
tools.ISSUE_TYPES = list(CFG["issue_keywords"].keys())

# 发送全 mock；owner notice / final 生成也走确定性桩，避免外网与副作用
SENT = []

def fake_send_text(chat_id, content, at_userid=None, at_name=None):
    SENT.append({"to": chat_id, "content": content, "at_name": at_name})
    return {"errcode": 0, "errmsg": "ok", "mock": True}

wecom.send_text = fake_send_text
llm.polish_owner_notice = lambda customer, raw, issue: f"客户{customer}反馈{raw}，请核实处理。"
llm.compose_final_reply = lambda customer, raw, issue, rc, sl, od: (
    f"您好，经核实{rc}，处理方案：{sl}，由{od}负责跟进。")

R = []

def check(name, ok, detail=""):
    R.append((name, bool(ok)))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))

print("=" * 72)
print("负责人反馈门禁专项测试（离线 mock，独立库）")
print("=" * 72)

# ---------- 1. 通知后等待负责人回复：不得自动推进 ----------
r1 = tools.create_complaint("今天送的白菜少了2颗", "数量短缺", GUARD_CHAT, "客户甲",
                            source_msg_id="GATE-001")
cid1 = r1["complaint_id"]
SENT.clear()
n1 = tools.send_message(GUARD_CHAT, "", complaint_id=cid1, purpose="notify")
c1 = st.get_complaint(cid1)
check("notify 发出后状态=notified 且记录通知时间/消息快照",
      n1.get("ok") and c1["status"] == "notified"
      and bool(c1.get("notified_at")) and int(c1.get("notified_msg_pk") or 0) > 0,
      f"status={c1['status']} notified_at={c1.get('notified_at')} pk={c1.get('notified_msg_pk')}")
check("通知后无负责人回复：final 被拒绝",
      tools.send_message(GUARD_CHAT, "", complaint_id=cid1, purpose="final").get("error")
      == "final_requires_feedback_ok", "")
check("通知后无负责人回复：禁止闭环",
      tools.update_complaint(cid1, status="closed").get("error") == "invalid_state_for_close", "")
check("通知后无负责人回复：状态仍为 notified 且未回复客户",
      st.get_complaint(cid1)["status"] == "notified"
      and not st.get_complaint(cid1).get("customer_replied"), "")

# ---------- 2. 机器人通知回显不能当反馈 ----------
notice_body = next(s["content"] for s in SENT if s["to"] == OWNER_UID)
st.insert_message("GATE-ECHO", OWNER_UID, "inbound", "冯启阳", "text",
                  notice_body.replace("\n", "\n  "), st.now())
echo_res = tools.update_complaint(cid1, status="feedback_ok", root_cause="原因",
                                  solution="方案", owner_dept="主责",
                                  feedback_msg_id="GATE-ECHO")
check("通知回显(含换行差异)被识别拒绝",
      echo_res.get("ok") is False and echo_res.get("error") == "feedback_is_robot_echo",
      str(echo_res))
check("超过300秒的自身外发消息仍能按文本识别回显",
      core._is_self_echo(OWNER_UID, "  " + notice_body + "  ", "2020-01-01 00:00:00"),
      "")

# ---------- 3. 系统模板/催办消息不能当反馈 ----------
st.insert_message("GATE-SYS", OWNER_UID, "inbound", "冯启阳", "text",
                  "【客诉催办】原因：客户催了\n方案：今日处理\n主责：仓储分拣", st.now())
sys_res = tools.update_complaint(cid1, status="feedback_ok", root_cause="客户催了",
                                 solution="今日处理", owner_dept="仓储分拣",
                                 feedback_msg_id="GATE-SYS")
check("系统模板/催办消息被识别拒绝",
      sys_res.get("ok") is False and sys_res.get("error") == "feedback_is_system_notice",
      str(sys_res))

# ---------- 4. 占位词不能当三要素 ----------
st.insert_message("GATE-PH", OWNER_UID, "inbound", "冯启阳", "text",
                  "原因：原因\n方案：解决方案\n主责：主责部门", st.now())
ph_res = tools.update_complaint(cid1, status="feedback_ok", root_cause="原因",
                                solution="解决方案", owner_dept="主责部门",
                                feedback_msg_id="GATE-PH")
check("通知占位词(原因/解决方案/主责部门)不能当反馈",
      ph_res.get("ok") is False and ph_res.get("error") == "feedback_element_invalid",
      str(ph_res))

# ---------- 5. 通知前旧消息不能当反馈 ----------
r2 = tools.create_complaint("今天送的白菜少了3颗", "数量短缺", GUARD_CHAT, "客户乙",
                            source_msg_id="GATE-002")
cid2 = r2["complaint_id"]
st.insert_message("GATE-OLD", OWNER_UID, "inbound", "冯启阳", "text",
                  "原因：旧原因\n方案：旧方案\n主责：旧部门", st.now())
tools.send_message(GUARD_CHAT, "", complaint_id=cid2, purpose="notify")
old_res = tools.update_complaint(cid2, status="feedback_ok", root_cause="旧原因",
                                 solution="旧方案", owner_dept="旧部门",
                                 feedback_msg_id="GATE-OLD")
check("通知前旧消息不能作为反馈",
      old_res.get("ok") is False and old_res.get("error") == "feedback_before_notify",
      str(old_res))

# ---------- 6. 真实反馈可用，但不可被第二张工单复用 ----------
r3 = tools.create_complaint("今天送的白菜少了4颗", "数量短缺", GUARD_CHAT, "客户丙",
                            source_msg_id="GATE-003")
cid3 = r3["complaint_id"]
tools.send_message(GUARD_CHAT, "", complaint_id=cid3, purpose="notify")
fb_text = "原因：分拣漏装3颗\n方案：今日17点前补发3颗白菜\n主责：仓储分拣部"
st.insert_message("GATE-FB-OK", OWNER_UID, "inbound", "冯启阳", "text", fb_text, st.now())
ok_res = tools.update_complaint(cid2, status="feedback_ok", root_cause="分拣漏装3颗",
                                solution="今日17点前补发3颗白菜", owner_dept="仓储分拣部",
                                feedback_msg_id="GATE-FB-OK")
check("通知后负责人真实私聊三要素反馈通过",
      ok_res.get("ok") is True, str(ok_res))
reuse_res = tools.update_complaint(cid3, status="feedback_ok", root_cause="分拣漏装3颗",
                                   solution="今日17点前补发3颗白菜", owner_dept="仓储分拣部",
                                   feedback_msg_id="GATE-FB-OK")
check("同一条反馈消息不能被第二张工单复用",
      reuse_res.get("ok") is False and reuse_res.get("error") == "feedback_msg_already_used",
      str(reuse_res))

# ---------- 7. 合法反馈后可 normal final/closed；仍保持门禁 ----------
SENT.clear()
f_res = tools.send_message(GUARD_CHAT, "", complaint_id=cid2, purpose="final")
c2 = st.get_complaint(cid2)
check("合法反馈后 final 发出并留痕",
      f_res.get("ok") and c2.get("customer_replied") == 1 and bool(c2.get("reply_content")),
      f"{f_res} replied={c2.get('customer_replied')}")
close_res = tools.update_complaint(cid2, status="closed")
check("final 后才允许闭环", close_res.get("ok") and st.get_complaint(cid2)["status"] == "closed",
      str(close_res))
check("闭环后不会因反馈门禁再被改写为 feedback_ok",
      tools.update_complaint(cid2, status="feedback_ok", root_cause="改写",
                             solution="改写", owner_dept="改写",
                             feedback_msg_id="GATE-FB-OK").get("ok") is False,
      "")

print("=" * 72)
fp = [n for n, ok in R if not ok]
print(f"总计 {len(R)} 项：通过 {len(R)-len(fp)}，失败 {len(fp)}")
if fp:
    print("失败项：", fp)
print("=" * 72)
sys.exit(1 if fp else 0)
