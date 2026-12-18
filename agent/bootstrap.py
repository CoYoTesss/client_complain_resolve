"""启动初始化与配置解析。

- resolve_all()：从前端配置表(cfg_*)解析群名->chat_id、负责人->userid，回填并同步到运行时表。
- bootstrap()：兼容旧入口，先 resolve_all，再 seed 参考数据。
"""
import json
import wecom
from state import State
import config as cfgmod


def _sync_runtime(st: State):
    """把 cfg_* 配置同步到运行时表(groups/departments)。

    前端 cfg_* 表是唯一真相源：先删除运行时表中已不在配置（或被禁用/未解析）
    的记录，再按配置重建，确保 agent 严格只监控前端启用的群、只通知前端配置的负责人。
    upsert_group 不覆盖 last_cursor_time，故增量游标在同步时保留。
    """
    now = st.now()

    # ---- 群：只保留前端已启用且已解析出 chat_id 的群 ----
    valid_groups = [g for g in st.get_cfg_groups() if g.get("chat_id") and g["enabled"]]
    valid_chat_ids = {g["chat_id"] for g in valid_groups}
    for g in st.get_groups(enabled_only=False):
        if g["chat_id"] not in valid_chat_ids:
            st.execute("DELETE FROM groups WHERE chat_id=?", (g["chat_id"],))
    for g in valid_groups:
        st.upsert_group(g["chat_id"], g["chat_name"], g.get("customer_name"))
        st.execute("UPDATE groups SET enabled=1, updated_at=? WHERE chat_id=?",
                   (now, g["chat_id"]))

    # ---- 部门负责人：只保留前端已启用且已解析出 userid 的负责人 ----
    valid_depts = [d for d in st.get_cfg_departments() if d.get("owner_userid") and d["enabled"]]
    valid_dept_keys = {(d["dept_name"], d["owner_name"]) for d in valid_depts}
    for d in st.query_all("SELECT dept_name, owner_name FROM departments"):
        if (d["dept_name"], d["owner_name"]) not in valid_dept_keys:
            st.execute("DELETE FROM departments WHERE dept_name=? AND owner_name=?",
                       (d["dept_name"], d["owner_name"]))
    for d in valid_depts:
        rows = st.query_all("SELECT issue_type FROM cfg_issue_dept WHERE dept_name=?",
                            (d["dept_name"],))
        issues = [r["issue_type"] for r in rows]
        # 运行时 departments 表无唯一约束，用「先删后插」保证幂等
        st.execute("DELETE FROM departments WHERE dept_name=? AND owner_name=?",
                   (d["dept_name"], d["owner_name"]))
        st.execute("""
            INSERT INTO departments(dept_name, owner_name, owner_userid, issue_types, enabled, updated_at)
            VALUES(?,?,?,?,1,?)
        """, (d["dept_name"], d["owner_name"], d["owner_userid"],
              json.dumps(issues, ensure_ascii=False), now))


def resolve_all():
    """解析所有未解析的配置项，返回明细。"""
    cfg = cfgmod.load_config()
    st = State(cfg["db_path"])
    detail = {"groups": [], "departments": [], "errors": []}

    # 群名 -> chat_id：始终以「当前配置的群名」为准重新解析，绝不使用过期 chat_id。
    # 这样前端改了群名后，agent 监控的群会跟着配置走，而不是固定在旧群。
    for g in st.get_cfg_groups():
        try:
            cid = wecom.resolve_group_by_name(g["chat_name"])
        except Exception as e:
            cid = None
            detail["errors"].append(f"群[{g['chat_name']}]解析异常: {str(e)[:100]}")
        old = g.get("chat_id")
        if not cid:
            # 群名解析不到：清空过期 chat_id，停用该群，避免继续监控错误的旧群
            note = "未找到同名群（请核对群名，或该群近6天无消息）；已停用避免监控错群"
            st.update_cfg_group_resolve(g["chat_name"], None, note)
            detail["errors"].append(f"群[{g['chat_name']}] 未找到，已停用（原chat_id已清除）")
            detail["groups"].append({"chat_name": g["chat_name"], "chat_id": None,
                                     "status": "not_found", "note": note})
            continue
        status = "ok" if not old else ("changed" if old != cid else "unchanged")
        if old != cid:
            note = "已按当前群名重新解析并更新 chat_id"
        else:
            note = "已解析"
        st.update_cfg_group_resolve(g["chat_name"], cid, note)
        detail["groups"].append({"chat_name": g["chat_name"], "chat_id": cid,
                                 "status": status, "note": note})

    # 负责人 -> userid
    for d in st.get_cfg_departments():
        owner = (d.get("owner_name") or "").strip()
        if not owner:
            detail["departments"].append({"dept_name": d["dept_name"], "owner_name": "",
                                          "userid": None, "status": "empty", "note": "未填写负责人"})
            continue
        if d.get("owner_userid"):
            detail["departments"].append({"dept_name": d["dept_name"], "owner_name": owner,
                                          "userid": d["owner_userid"], "status": "unchanged"})
            continue
        try:
            uid = wecom.resolve_userid(owner)
        except Exception as e:
            uid = None
            detail["errors"].append(f"负责人[{owner}]解析异常: {str(e)[:100]}")
        st.update_cfg_dept_resolve(d["dept_name"], owner, uid,
                                   "已解析" if uid else "通讯录未找到")
        detail["departments"].append({"dept_name": d["dept_name"], "owner_name": owner,
                                      "userid": uid, "status": "ok" if uid else "not_found"})

    _sync_runtime(st)
    return detail


def bootstrap():
    """兼容旧入口。"""
    cfg = cfgmod.load_config()
    st = State(cfg["db_path"])
    resolve_all()
    st.seed_reference(cfg)
    return st


if __name__ == "__main__":
    r = resolve_all()
    print(json.dumps(r, ensure_ascii=False, indent=2))
