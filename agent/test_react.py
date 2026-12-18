"""安全联调：验证 DeepSeek 判断 + 工具调用链路，绝不真的发消息。"""
import json
import config as cfgmod
import state as statemod
import wecom
import tools
import core

CFG = cfgmod.load_config()
# 关闭所有发送开关
CFG["safety"].update({"auto_send_notify": False, "auto_send_reminder": False,
                      "auto_escalate": False, "auto_customer_reply": False})

# 劫持底层发送：只记录，不真发
_sent = []
def fake_send_text(chat_id, content, at_userid=None, at_name=None):
    _sent.append({"chat_id": chat_id, "content": content, "at": at_userid, "at_name": at_name})
    return {"ok": True, "dry_run": True}
wecom.send_text = fake_send_text
wecom.send_markdown = lambda cid, c: {"ok": True, "dry_run": True}

# 用干净的测试库
import shutil, os
test_db = str(cfgmod.BASE_DIR / "test_react.db")
if os.path.exists(test_db):
    os.remove(test_db)
CFG["db_path"] = test_db
st = statemod.State(test_db)
tools.STATE = st
core.STATE = st
st.seed_reference(CFG)
gid = "wrwiDjdAAATPMSF0PxupmoNucUNtGy_A"
st.upsert_group(gid, "客诉解决测试群")

# 构造一条真实客诉消息
ctx = {
    "current_time": st.now(),
    "new_messages": [{
        "msg_id": "TEST-REAL-001", "chat_id": gid, "chat_name": "客诉解决测试群",
        "sender": "窗边的小豆豆", "type": "text",
        "content": "这次的米怎么这样，蒸出来里面有这个红色硬芯", "time": "2026-12-17 12:33:10",
    }],
    "pending_reminder": [], "pending_escalation": [], "awaiting_reply": [],
    "open_complaints": [],
    "issue_types": list(CFG.get("issue_keywords", {}).keys()),
    "departments": [{"dept": d["dept_name"], "owner": d.get("owner_name"),
                     "issues": d.get("issue_types", [])} for d in CFG.get("departments", [])],
    "std_replies": CFG.get("std_replies", {}),
    "errors": [],
}

print("=== 调用 DeepSeek ReAct 循环 ===")
outcome = core.react_loop(json.dumps(ctx, ensure_ascii=False, indent=1))
print("outcome:", json.dumps(outcome, ensure_ascii=False))
print("\n=== 生成的客诉 ===")
for c in st.get_complaints():
    print(f"  {c['complaint_id']} | {c['issue_type']} | {c['status']} | {c['raw_content'][:40]}")
print("\n=== 拦截的消息（未真实发送）===")
for s in _sent:
    print(f"  -> {s['chat_id'][:12]}... | {s['content'][:120]}")
print("\n=== 动作记录 ===")
for a in st.query_all("SELECT tool_name, complaint_id, result FROM actions"):
    print(f"  {a['tool_name']} | {a['complaint_id']}")
