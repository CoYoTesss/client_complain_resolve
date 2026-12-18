"""命令行入口：python main.py <命令>

命令：
  init     - 初始化数据库与基础数据（解析群名、负责人）
  once     - 跑一轮完整流程（真实调用模型与发送）
  dry      - 只感知不调模型（查看会拉到什么消息）
  start    - 常驻运行（Ctrl+C 停止）
  status   - 查看当前状态（客诉统计、群、游标）
  report   - 生成当月月报
  test     - 安全联调（劫持发送，验证判断链路）
  web      - 启动配置界面（浏览器访问 http://127.0.0.1:8765）
  seed-config - 导入 Excel 的 9 类问题配置（仅空表时导入，不覆盖）
"""
import sys
import json
from datetime import datetime

import config as cfgmod
from state import State
import bootstrap


def cmd_init():
    st = bootstrap.bootstrap()
    groups = st.get_groups()
    print(f"[init] 数据库就绪: {cfgmod.load_config()['db_path']}")
    print(f"[init] 群 {len(groups)} 个:")
    for g in groups:
        print(f"   - {g['chat_name']} ({g['chat_id'][:12]}...) 游标={g.get('last_cursor_time') or '无'}")
    depts = st.query_all("SELECT dept_name, owner_name, owner_userid FROM departments")
    print(f"[init] 部门 {len(depts)} 个:")
    for d in depts:
        print(f"   - {d['dept_name']}: {d['owner_name'] or '(未配置)'} {'(已解析)' if d['owner_userid'] else ''}")


def cmd_dry():
    import core
    r = core.run_once(dry_run=True)
    print(f"感知结果: {r.get('obs')}")
    if r.get("context"):
        ctx = json.loads(r["context"])
        print(f"\n新消息 {len(ctx['new_messages'])} 条:")
        for m in ctx["new_messages"][:20]:
            print(f"   [{m['time']}] {m['sender']} ({m['type']}): {m['content'][:70]}")
        if ctx.get("errors"):
            print("\n错误:", ctx["errors"])


def cmd_once():
    import core
    r = core.run_once()
    print(json.dumps(r, ensure_ascii=False, indent=2))


def cmd_start():
    import core
    print(f"[start] agent 常驻启动，间隔 {cfgmod.load_config()['poll_interval_seconds']} 秒。Ctrl+C 停止。")
    try:
        core.run_forever()
    except KeyboardInterrupt:
        print("\n[start] 已停止（状态已落库）")


def cmd_status():
    cfg = cfgmod.load_config()
    st = State(cfg["db_path"])
    rows = st.query_all("SELECT status, COUNT(*) n FROM complaints GROUP BY status")
    print("客诉统计:")
    for r in rows:
        print(f"   {r['status']}: {r['n']}")
    total = st.query_one("SELECT COUNT(*) n FROM complaints")["n"]
    print(f"   总计: {total}")
    print("\n群与游标:")
    for g in st.get_groups(enabled_only=False):
        print(f"   {g['chat_name']}: 游标={g.get('last_cursor_time') or '无'} enabled={g['enabled']}")
    print("\n最近动作:")
    for a in st.query_all("SELECT tool_name, complaint_id, created_at FROM actions ORDER BY action_id DESC LIMIT 10"):
        print(f"   [{a['created_at']}] {a['tool_name']} {a['complaint_id']}")


def cmd_report():
    import tools
    r = tools.generate_report()
    print(json.dumps(r, ensure_ascii=False, indent=2))


def cmd_test():
    import subprocess
    subprocess.run([sys.executable, str(cfgmod.BASE_DIR / "test_react.py")])


def cmd_web():
    import webui_server
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 8765
    webui_server.main(port)


def cmd_seed_config():
    import seed_config
    r = seed_config.seed()
    print(f"[seed-config] 导入问题类别 {r['issue_types']} 类，部门空壳 {r['depts']} 个，群 {r['groups']} 个")


def main():
    cmds = {"init": cmd_init, "dry": cmd_dry, "once": cmd_once, "start": cmd_start,
            "status": cmd_status, "report": cmd_report, "test": cmd_test,
            "web": cmd_web, "seed-config": cmd_seed_config}
    if len(sys.argv) < 2 or sys.argv[1] not in cmds:
        print(__doc__)
        return
    cmds[sys.argv[1]]()


if __name__ == "__main__":
    main()
