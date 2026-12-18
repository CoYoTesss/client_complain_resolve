"""轻量配置后端：标准库 http.server，提供配置读写 API + 静态页面。

启动：python webui_server.py [端口]   默认 8765
前端访问：http://127.0.0.1:8765
"""
from __future__ import annotations

import json
import sys
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse

import config as cfgmod
from state import State
import bootstrap

BASE = Path(__file__).resolve().parent
WEB_DIR = BASE / "web"
STATE = State(cfgmod.load_config()["db_path"])


def ok(data=None):
    return {"ok": True, "data": data}


def fail(msg):
    return {"ok": False, "error": str(msg)}


# ---------------- 业务逻辑 ----------------

def api_get_config():
    """返回前端所需的全部配置。"""
    groups = STATE.get_cfg_groups()
    depts = STATE.get_cfg_departments()
    issue_depts = STATE.get_cfg_issue_depts()
    base_kw = cfgmod.load_config().get("issue_keywords", {}) or {}
    kw_db = {r["issue_type"]: json.loads(r["keywords"] or "[]")
             for r in STATE.query_all("SELECT * FROM cfg_issue_keywords")}
    keywords = {}
    for it in list(base_kw.keys()) + [k for k in kw_db if k not in base_kw]:
        keywords[it] = list(dict.fromkeys(list(base_kw.get(it, [])) + list(kw_db.get(it, []))))
    replies = {r["issue_type"]: r["reply_text"]
               for r in STATE.query_all("SELECT * FROM cfg_std_replies")}
    # 旧页面保存可能带回旧版默认话术：统一规范为仅“已收到/正在核实”的版本
    try:
        from state import normalize_std_reply
        replies = {k: normalize_std_reply(v) for k, v in replies.items()}
    except Exception:
        pass
    # issue_types = 去重类别 + 关键词 + 话术 + 责任部门
    type_names = []
    for r in issue_depts:
        if r["issue_type"] not in type_names:
            type_names.append(r["issue_type"])
    for name in list(keywords) + list(replies):
        if name not in type_names:
            type_names.append(name)
    issue_types = []
    for i, name in enumerate(type_names):
        issue_types.append({
            "issue_type": name,
            "depts": [m["dept_name"] for m in issue_depts if m["issue_type"] == name],
            "keywords": keywords.get(name, []),
            "reply": replies.get(name, ""),
            "sort_order": i,
        })
    return ok({
        "groups": groups,
        "departments": depts,
        "issue_types": issue_types,
        "available_groups": None,  # 按需加载
    })


def api_save_groups(items):
    if not isinstance(items, list):
        return fail("groups 必须是数组")
    clean = []
    seen = set()
    for g in items:
        name = str(g.get("chat_name", "")).strip()
        if not name or name in seen:
            continue
        seen.add(name)
        clean.append({
            "chat_name": name,
            "customer_name": str(g.get("customer_name", "")).strip(),
            "enabled": bool(g.get("enabled", True)),
            "chat_id": g.get("chat_id"),
            "resolve_note": g.get("resolve_note", ""),
        })
    STATE.replace_cfg_groups(clean)
    return ok({"saved": len(clean)})


def api_save_departments(items):
    if not isinstance(items, list):
        return fail("departments 必须是数组")
    clean = []
    seen = set()
    for d in items:
        dept = str(d.get("dept_name", "")).strip()
        owner = str(d.get("owner_name", "")).strip()
        # 允许 owner 为空：先建部门、后填负责人（空值不参与去重）
        if not dept or (dept, owner) in seen:
            continue
        seen.add((dept, owner))
        clean.append({
            "dept_name": dept, "owner_name": owner,
            "owner_userid": d.get("owner_userid"),
            "enabled": bool(d.get("enabled", True)),
        })
    STATE.replace_cfg_departments(clean)
    return ok({"saved": len(clean)})


def api_save_issue_types(items):
    if not isinstance(items, list):
        return fail("issue_types 必须是数组")
    mapping, keywords, replies = [], {}, {}
    for it in items:
        name = str(it.get("issue_type", "")).strip()
        if not name:
            continue
        for d in it.get("depts", []) or []:
            d = str(d).strip()
            if d:
                mapping.append({"issue_type": name, "dept_name": d,
                                "sort_order": it.get("sort_order", 0)})
        keywords[name] = it.get("keywords", []) or []
        replies[name] = str(it.get("reply", "") or "")
    STATE.replace_cfg_issue_depts(mapping, keywords, replies)
    return ok({"saved": len(items)})


def api_resolve():
    """触发企微 ID 解析：群名->chat_id，负责人->userid。返回解析明细。"""
    result = bootstrap.resolve_all()
    return ok(result)


def api_available_groups():
    try:
        gs = bootstrap.wecom.list_groups()
        return ok([{"chat_name": g.get("chat_name"), "chat_id": g.get("chat_id"),
                    "msg_count": g.get("msg_count")} for g in gs])
    except Exception as e:
        return fail(e)


def api_status():
    cfg = cfgmod.reload_config()
    return ok({
        "db_path": cfg["db_path"],
        "groups": len(cfg.get("groups", [])),
        "departments": len(cfg.get("departments", [])),
        "issue_types": len(cfg.get("issue_keywords", {})),
        "api_key_set": bool(cfg.get("api_key")),
    })


ROUTES = {
    "GET /api/config": lambda _: api_get_config(),
    "GET /api/status": lambda _: api_status(),
    "GET /api/groups/available": lambda _: api_available_groups(),
    "POST /api/groups": lambda d: api_save_groups(d.get("items")),
    "POST /api/departments": lambda d: api_save_departments(d.get("items")),
    "POST /api/issue-types": lambda d: api_save_issue_types(d.get("items")),
    "POST /api/resolve": lambda _: api_resolve(),
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass  # 静默，避免刷屏

    def _send(self, status, body, content_type="application/json; charset=utf-8"):
        data = body.encode("utf-8") if isinstance(body, str) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        # 允许本地 file:// 页面(origin=null)跨域读写配置
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        """跨域预检请求：直接返回允许的来源/方法/请求头。"""
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path
        key = "GET " + path
        if key in ROUTES:
            try:
                self._send(200, ROUTES[key](None))
            except Exception as e:
                self._send(500, fail(e))
            return
        # 静态页面
        if path in ("/", "/index.html"):
            page = WEB_DIR / "index.html"
            if page.exists():
                self._send(200, page.read_text(encoding="utf-8"), "text/html; charset=utf-8")
            else:
                self._send(404, "web/index.html 不存在")
            return
        # 静态资源（简单防目录穿越）
        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            f = WEB_DIR / rel
            if f.exists() and WEB_DIR in f.resolve().parents:
                self._send(200, f.read_bytes(), self._guess(f))
                return
        self._send(404, fail("not found"))

    def do_POST(self):
        path = urlparse(self.path).path
        key = "POST " + path
        if key not in ROUTES:
            self._send(404, fail("not found"))
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length).decode("utf-8") if length else "{}"
            data = json.loads(raw) if raw.strip() else {}
            self._send(200, ROUTES[key](data))
        except Exception as e:
            self._send(500, fail(e))

    @staticmethod
    def _guess(f: Path):
        s = f.suffix.lower()
        return {".css": "text/css; charset=utf-8", ".js": "application/javascript; charset=utf-8",
                ".png": "image/png", ".ico": "image/x-icon"}.get(s, "application/octet-stream")


def main(port=8765):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"[webui] 配置界面已启动: http://127.0.0.1:{port}  (Ctrl+C 停止)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[webui] 已停止")
        srv.shutdown()


if __name__ == "__main__":
    main()
