# -*- coding: utf-8 -*-
"""关键防线专项回归测试：测试标识透传 / 串台 / @真实姓名 / 当日统计。

基于当前 config.yaml 的前端配置，构造两类真实客诉，走完整链路，
发送全劫持(mock)，逐项校验。使用独立库 test_guard.db，不污染生产库。
"""
import os, sys, json, copy, re
from pathlib import Path
from datetime import datetime

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

import config as cfgmod
CFG = copy.deepcopy(cfgmod.load_config())
TEST_DB = str(BASE / "test_guard.db")
if os.path.exists(TEST_DB):
    os.remove(TEST_DB)
CFG["db_path"] = TEST_DB
CFG["report_dir"] = str(BASE / "_test_reports")
CFG["media_dir"] = str(BASE / "media")
CFG["log_dir"] = str(BASE / "logs")
for d in (CFG["report_dir"], CFG["media_dir"], CFG["log_dir"]):
    os.makedirs(d, exist_ok=True)
OWNER_UID = "wowiDjdAAARgNd8R-C0yci9RZEHZIG9w"
for d in CFG["departments"]:
    d["owner_userid"] = OWNER_UID
    if not d.get("owner_name"):
        d["owner_name"] = "冯启阳"

import state as statemod
import wecom, tools, llm

st = statemod.State(TEST_DB)
st.seed_reference(CFG)
st.upsert_group("GUARD_CHAT", "测试群3", "冯启阳")
# 覆盖模块级 STATE / CFG
for m in (tools, llm):
    m.CFG = CFG
    m.STATE = st
tools.ISSUE_TYPES = list(CFG["issue_keywords"].keys())

SENT = []
def fake_send_text(chat_id, content, at_userid=None, at_name=None):
    SENT.append({"to": chat_id, "content": content, "at_name": at_name})
    return {"errcode": 0, "errmsg": "ok", "mock": True}
wecom.send_text = fake_send_text
wecom.send_markdown = lambda c, t: {"errcode": 0, "mock": True}

R = []
def check(name, ok, detail=""):
    R.append((name, bool(ok)))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))

print("=" * 70)
print("关键防线专项测试（发送全 mock，独立库）")
print("=" * 70)

# ---- 客诉1：白菜数量短缺（带测试标识，验证净化） ----
r1 = tools.create_complaint(
    "【端到端复测 E2E-2026X】客户说今天送的白菜订单写5颗实际只到3颗，数量短缺，要求补发",
    "退换要求", "GUARD_CHAT", "张三", source_msg_id="GUARD-001")
check("客诉1建单成功", r1.get("ok"), str(r1))
cid1 = r1["complaint_id"]
c1 = st.get_complaint(cid1)
check("客诉1净化掉测试标识", "E2E" not in c1["raw_content"] and "复测" not in c1["raw_content"]
      and "白菜" in c1["raw_content"], c1["raw_content"])
check("客诉1分类=数量短缺(非退换要求)", c1["issue_type"] == "数量短缺", c1["issue_type"])
exp1 = set(tools.depts_for_issue(c1["issue_type"]))
check("客诉1责任部门严格按前端配置分配",
      set(json.loads(c1["responsible_depts"])) == exp1,
      f"实际={json.loads(c1['responsible_depts'])} 配置={exp1}")

# ---- 客诉2：土豆品质不良（带批次号，验证净化+分类） ----
r2 = tools.create_complaint(
    "FLOW-2026B 客户反馈今天到的土豆发软、裂口还渗汁，品质太差，要退货",
    "退换要求", "GUARD_CHAT", "李四", source_msg_id="GUARD-002")
check("客诉2建单成功", r2.get("ok"), str(r2))
cid2 = r2["complaint_id"]
c2 = st.get_complaint(cid2)
check("客诉2净化掉批次号", "FLOW" not in c2["raw_content"] and "土豆" in c2["raw_content"], c2["raw_content"])
check("客诉2分类=品质不良(实质问题优先)", c2["issue_type"] == "品质不良", c2["issue_type"])
exp2 = set(tools.depts_for_issue(c2["issue_type"]))
check("客诉2责任部门严格按前端配置分配",
      set(json.loads(c2["responsible_depts"])) == exp2,
      f"实际={json.loads(c2['responsible_depts'])} 配置={exp2}")

# ---- 群通知 + 私聊负责人：验证串台/@姓名/内容 ----
SENT.clear()
nr1 = tools.send_message("GUARD_CHAT", f"客户问题已收到，工单{cid1}", complaint_id=cid1, purpose="notify")
group_msgs = [s for s in SENT if s["to"] == "GUARD_CHAT"]
dm_msgs = [s for s in SENT if s["to"] == OWNER_UID]
check("客诉1群内@为真实姓名张三", any(s["at_name"] == "张三" for s in group_msgs),
      str([s["at_name"] for s in group_msgs]))
check("客诉1已私聊负责人(计调/仓储分拣合并1人)", len(dm_msgs) >= 1, f"{len(dm_msgs)} 条私聊")
dm1 = " || ".join(s["content"] for s in dm_msgs)
check("客诉1私聊内容含客户+问题(白菜/数量短缺)", "张三" in dm1 and "白菜" in dm1 and "数量短缺" in dm1, dm1[:200])
check("客诉1私聊无测试标识", "E2E" not in dm1 and "复测" not in dm1 and "FLOW" not in dm1, dm1[:160])
check("客诉1私聊无串台(未混入土豆/番茄/硬芯)",
      not any(w in dm1 for w in ["土豆", "番茄", "硬芯", "李四", "发软", "裂口", "渗汁"]), dm1[:200])
check("客诉1负责人通知要求私聊回复(不在客户群)",
      "直接回复本单聊" in dm1 and "无需在客户群回复" in dm1, dm1[-100:])
check("负责人通知不含工单编号", "CS-" not in dm1, dm1[:140])
check("负责人通知不检索历史(无历史分析/同类案例)",
      "历史分析" not in dm1 and "近期同类案例" not in dm1 and "历史同类" not in dm1, dm1[:180])
check("负责人通知含客户/客诉内容/类别/责任部门/处理截止时间",
      all(k in dm1 for k in ["客户：", "客诉内容：", "问题类别：", "责任部门：", "处理截止时间："]),
      dm1[:240])
check("客诉1通知@为姓名非userid代码",
      all(not ((s.get("at_name") or "").startswith(("wo", "wr"))) for s in SENT),
      str([s["at_name"] for s in SENT]))

# 客诉2 私聊，确认不与客诉1串台
SENT.clear()
nr2 = tools.send_message("GUARD_CHAT", f"客户问题已收到，工单{cid2}", complaint_id=cid2, purpose="notify")
dm2_msgs = [s for s in SENT if s["to"] == OWNER_UID]
body2 = " ".join(s["content"] for s in dm2_msgs)
check("客诉2私聊内容=土豆/品质不良", "土豆" in body2 and "品质不良" in body2, body2[:160])
check("客诉2私聊无白菜/数量短缺串台",
      "白菜" not in body2 and "数量短缺" not in body2, body2[:160])
check("客诉2私聊无测试标识", "E2E" not in body2 and "FLOW" not in body2, body2[:160])

# ---- 反馈缺要素：只私聊负责人，绝不发到客户群 ----
SENT.clear()
mr = tools.mark_feedback_invalid(cid2, ["方案", "主责"])
check("反馈不完整只私聊负责人且不发客户群",
      mr.get("ok") and len(SENT) >= 1 and all(s["to"] == OWNER_UID for s in SENT)
      and not any(s["to"] == "GUARD_CHAT" for s in SENT), str(SENT))
check("反馈不完整私聊内容含缺失项与私聊回复指引",
      any("方案" in s["content"] and "主责" in s["content"] and "本单聊" in s["content"] for s in SENT),
      " || ".join(s["content"][:60] for s in SENT))
check("反馈不完整私聊内容不含工单内客户原文泄露到群",
      not any(s["to"] == "GUARD_CHAT" for s in SENT), str([s["to"] for s in SENT]))
check("反馈补充提醒不含工单编号",
      all("CS-" not in s["content"] for s in SENT), " || ".join(s["content"][:60] for s in SENT))

# ---- 标准受理答复：按问题类别发送配置话术（仅已收到/正在核实，无处理结论） ----
expected_std1 = tools.std_reply_for(c1["issue_type"])
expected_std2 = tools.std_reply_for(c2["issue_type"])
check("客诉1客户群收到本类别标准受理话术",
      any(s["content"] == expected_std1 for s in group_msgs),
      f"实际={[s['content'][:40] for s in group_msgs]}")
check("客诉1标准受理话术来自前端配置且无处理结论/部门/方案",
      expected_std1 == CFG["std_replies"]["数量短缺"]
      and not any(w in expected_std1 for w in ["补发", "赔偿", "退款", "仓储", "分拣", "原因", "方案"]),
      expected_std1)
check("客诉2标准受理话术按类别区分",
      expected_std2 == CFG["std_replies"]["品质不良"] and expected_std2 != expected_std1,
      expected_std2)

# ---- 对客最终回复门禁：未反馈不得发最终回复/不得闭环 ----
SENT.clear()
bad_final = tools.send_message("GUARD_CHAT", "模型自拟最终结论", complaint_id=cid2, purpose="final")
check("未反馈(feedback_ok前)禁止发最终对客回复",
      bad_final.get("ok") is False and bad_final.get("error") == "final_requires_feedback_ok"
      and not SENT, str(bad_final))
bad_close = tools.update_complaint(cid2, status="closed")
check("未反馈禁止闭环", bad_close.get("ok") is False and bad_close.get("error") == "invalid_state_for_close",
      str(bad_close))
bad_fb = tools.update_complaint(cid2, status="feedback_ok",
                                root_cause="臆造原因", solution="臆造方案", owner_dept="臆造部门")
check("未传 feedback_msg_id 拒绝反馈落库",
      bad_fb.get("ok") is False and bad_fb.get("error") == "feedback_msg_id_required",
      str(bad_fb))

# ---- 负责人真实私聊反馈原文校验 ----
fb_text = "原因：分拣漏装\n方案：补发2颗白菜\n主责：仓储分拣"
st.insert_message("GUARD-FB-1", OWNER_UID, "inbound", "冯启阳", "text", fb_text, st.now())
st.insert_message("GUARD-GRP-FB", "GUARD_CHAT", "inbound", "张三", "text",
                  "原因：群内假原因\n方案：群内假方案\n主责：群内假主责", st.now())
wrong_src = tools.update_complaint(cid1, status="feedback_ok", root_cause="群内假原因",
                                   solution="群内假方案", owner_dept="群内假主责",
                                   feedback_msg_id="GUARD-GRP-FB")
check("客户群消息不能冒充负责人反馈",
      wrong_src.get("ok") is False and wrong_src.get("error") == "feedback_not_from_owner_private_message",
      str(wrong_src))
not_verbatim = tools.update_complaint(cid1, status="feedback_ok", root_cause="分拣漏装",
                                      solution="补发两颗白菜", owner_dept="仓储分拣",
                                      feedback_msg_id="GUARD-FB-1")
check("三要素必须逐字来自负责人私聊原文(改写被拒)",
      not_verbatim.get("ok") is False and not_verbatim.get("error") == "feedback_elements_not_verbatim",
      str(not_verbatim))
fb_ok = tools.update_complaint(cid1, status="feedback_ok", root_cause="分拣漏装",
                               solution="补发2颗白菜", owner_dept="仓储分拣",
                               feedback_msg_id="GUARD-FB-1")
check("负责人真实私聊三要素校验通过并落库",
      fb_ok.get("ok") is True, str(fb_ok))
c1_after_fb = st.get_complaint(cid1)
check("反馈原文与来源消息ID已留痕",
      c1_after_fb.get("feedback_raw") == fb_text and c1_after_fb.get("feedback_msg_id") == "GUARD-FB-1",
      f"raw={c1_after_fb.get('feedback_raw')!r} msg={c1_after_fb.get('feedback_msg_id')}")

# ---- 对客最终回复：仅限本单原群、幂等一次、内容基于真实反馈 ----
early_close = tools.update_complaint(cid1, status="closed")
check("未发最终对客回复禁止闭环",
      early_close.get("ok") is False and early_close.get("error") == "final_reply_not_sent_before_close",
      str(early_close))
st.upsert_group("GUARD_CHAT_2", "测试群X", "客户乙")
wrong_chat = tools.send_message("GUARD_CHAT_2", "", complaint_id=cid1, purpose="final")
check("最终回复禁止发到非本单原群",
      wrong_chat.get("ok") is False and wrong_chat.get("error") == "final_chat_mismatch",
      str(wrong_chat))
no_cid = tools.send_message("GUARD_CHAT", "", purpose="final")
check("最终回复必须显式绑定本单号(无兜底串台)",
      no_cid.get("ok") is False and no_cid.get("error") == "complaint_id_required_for_final",
      str(no_cid))
SENT.clear()
fr = tools.send_message("GUARD_CHAT", "模型自拟：已退款100元，历史同类客诉都这样处理", complaint_id=cid1, purpose="final")
final_group = [s for s in SENT if s["to"] == "GUARD_CHAT"]
final_text = final_group[0]["content"] if final_group else ""
check("最终回复只发本单原群且@客户姓名",
      fr.get("ok") is True and len(final_group) == 1 and final_group[0]["at_name"] == "张三",
      f"{fr} sent={[(s['to'], s['at_name']) for s in SENT]}")
check("最终回复忽略模型自拟内容(不含臆造退款/历史)",
      "退款100元" not in final_text and "历史" not in final_text and "模型自拟" not in final_text,
      final_text[:160])
check("最终回复基于负责人真实反馈三要素",
      all(w in final_text for w in ["补发", "仓储"]) and ("漏装" in final_text or "分拣" in final_text),
      final_text[:160])
check("最终回复不含工单编号/内部字样",
      not any(w in final_text for w in ["CS-", "工单", "负责人反馈", "主责部门", "【"]),
      final_text[:160])
SENT.clear()
fr2 = tools.send_message("GUARD_CHAT", "", complaint_id=cid1, purpose="final")
check("最终回复幂等只发一次",
      fr2.get("ok") is True and fr2.get("skipped") == "already_replied" and not SENT,
      f"{fr2} sent={len(SENT)}")
tools.update_complaint(cid1, status="closed")
cc1 = st.get_complaint(cid1)
check("客诉1闭环状态=closed", cc1["status"] == "closed", cc1["status"])
check("客诉1三要素逐字落库",
      cc1["root_cause"] == "分拣漏装" and cc1["solution"] == "补发2颗白菜" and cc1["owner_dept"] == "仓储分拣",
      f"{cc1['root_cause']}/{cc1['solution']}/{cc1['owner_dept']}")
check("客诉1对客回复已留痕", bool(cc1.get("reply_content")), str(cc1.get("reply_content"))[:120])

# ---- 当日统计：只统计当天 ----
rep = tools.generate_report()
from pathlib import Path as _P
txt = _P(rep["path"]).read_text(encoding="utf-8")
check("当日统计仅当天日期", rep["date"] == datetime.now().strftime("%Y-%m-%d"), rep["date"])
check("当日统计不含‘本月总览’", "本月总览" not in txt, "")
check("当日统计含今日总数2", rep["total"] == 2, f"total={rep['total']}")
check("当日统计已处理1/未处理1", rep["closed"] == 1 and rep["pending"] == 1,
      f"closed={rep['closed']} pending={rep['pending']}")

print("=" * 70)
fp = [n for n, ok in R if not ok]
print(f"总计 {len(R)} 项：通过 {len(R)-len(fp)}，失败 {len(fp)}")
if fp:
    print("失败项：", fp)
print("=" * 70)
