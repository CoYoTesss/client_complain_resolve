"""数据库层：建表（幂等）与 CRUD 封装。"""
import sqlite3
import json
from datetime import datetime
from contextlib import contextmanager

DDL = """
CREATE TABLE IF NOT EXISTS groups (
    chat_id          TEXT PRIMARY KEY,
    chat_name        TEXT NOT NULL,
    customer_name    TEXT,
    enabled          INTEGER DEFAULT 1,
    last_cursor_time TEXT,
    created_at       TEXT,
    updated_at       TEXT
);

-- 负责人私聊反馈游标（单聊 chat_id=负责人 userid；反馈不走客户群）
CREATE TABLE IF NOT EXISTS private_cursors (
    chat_id          TEXT PRIMARY KEY,
    owner_name       TEXT,
    last_cursor_time TEXT,
    updated_at       TEXT
);

CREATE TABLE IF NOT EXISTS issue_types (
    type_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    type_name   TEXT UNIQUE NOT NULL,
    keywords    TEXT,
    sort_order  INTEGER
);

CREATE TABLE IF NOT EXISTS std_replies (
    reply_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    type_name  TEXT NOT NULL,
    reply_text TEXT NOT NULL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS departments (
    dept_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    dept_name    TEXT NOT NULL,
    owner_name   TEXT NOT NULL,
    owner_userid TEXT,
    issue_types  TEXT,
    enabled      INTEGER DEFAULT 1,
    updated_at   TEXT
);

CREATE TABLE IF NOT EXISTS complaints (
    complaint_id        TEXT PRIMARY KEY,
    source_msg_id       TEXT,
    created_at          TEXT NOT NULL,
    source_chat_id      TEXT NOT NULL,
    source_chat_type    TEXT,
    sender_name         TEXT,
    raw_content         TEXT,
    image_paths         TEXT,
    improvement_request TEXT,
    summary             TEXT,
    issue_type          TEXT,
    is_recurring        INTEGER DEFAULT 0,
    responsible_depts   TEXT,
    status              TEXT NOT NULL,
    deadline            TEXT,
    root_cause          TEXT,
    solution            TEXT,
    owner_dept          TEXT,
    notified_at         TEXT,
    notified_msg_id     TEXT,
    notified_msg_pk     INTEGER DEFAULT 0,
    feedback_raw        TEXT,
    feedback_msg_id     TEXT,
    feedback_ok_at      TEXT,
    customer_replied    INTEGER DEFAULT 0,
    reply_content       TEXT,
    closed_at           TEXT,
    note                TEXT
);

CREATE TABLE IF NOT EXISTS messages (
    msg_pk       INTEGER PRIMARY KEY AUTOINCREMENT,
    msg_id       TEXT NOT NULL UNIQUE,
    complaint_id TEXT,
    chat_id      TEXT,
    direction    TEXT,
    sender       TEXT,
    msg_type     TEXT,
    content      TEXT,
    send_time    TEXT,
    created_at   TEXT
);

CREATE TABLE IF NOT EXISTS actions (
    action_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL UNIQUE,
    tool_name    TEXT,
    complaint_id TEXT,
    chat_id      TEXT,
    content      TEXT,
    result       TEXT,
    created_at   TEXT
);

CREATE TABLE IF NOT EXISTS history_stats (
    stat_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    dept_name    TEXT,
    issue_type   TEXT,
    complaint_id TEXT,
    occurred_at  TEXT,
    month        TEXT
);

-- ===== 前端配置表（web 界面写入，与运行时数据解耦）=====
CREATE TABLE IF NOT EXISTS cfg_groups (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_name    TEXT NOT NULL UNIQUE,
    customer_name TEXT,
    enabled      INTEGER DEFAULT 1,
    chat_id      TEXT,
    resolved     INTEGER DEFAULT 0,
    resolve_note TEXT,
    updated_at   TEXT
);

CREATE TABLE IF NOT EXISTS cfg_departments (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    dept_name    TEXT NOT NULL,
    owner_name   TEXT NOT NULL,
    owner_userid TEXT,
    resolved     INTEGER DEFAULT 0,
    enabled      INTEGER DEFAULT 1,
    updated_at   TEXT,
    UNIQUE(dept_name, owner_name)
);

CREATE TABLE IF NOT EXISTS cfg_issue_dept (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    issue_type  TEXT NOT NULL,
    dept_name   TEXT NOT NULL,
    sort_order  INTEGER DEFAULT 0,
    UNIQUE(issue_type, dept_name)
);

CREATE TABLE IF NOT EXISTS cfg_issue_keywords (
    issue_type TEXT PRIMARY KEY,
    keywords   TEXT
);

CREATE TABLE IF NOT EXISTS cfg_std_replies (
    issue_type TEXT PRIMARY KEY,
    reply_text TEXT
);

CREATE TABLE IF NOT EXISTS cfg_settings (
    key        TEXT PRIMARY KEY,
    value      TEXT,
    updated_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_complaints_source_msg ON complaints(source_msg_id) WHERE source_msg_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_complaints_status ON complaints(status);
CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id, send_time);
CREATE INDEX IF NOT EXISTS idx_history_month ON history_stats(month);
"""


# 旧版前端默认话术（含处理承诺/部门/结论）→ 新版仅“已收到/正在核实”话术。
# 用于兼容已打开的旧配置页面保存时把旧默认值写回数据库的情况；
# 自定义话术不受影响（不在映射中则原样保留）。
LEGACY_STD_REPLIES = {
    "您好，您反馈的商品品质问题我们已收到，已转交品控与采购核实处理，会尽快给您答复。":
        "您好，您反馈的商品品质问题我们已收到，正在核实，稍后回复您。",
    "您好，您反馈的发货不符问题我们已收到，正在核实订单与分拣记录，会尽快为您处理。":
        "您好，您反馈的发错/品牌不符问题我们已收到，正在核实，稍后回复您。",
    "您好，您反馈的数量问题我们已收到，正在核对并会尽快补发给到您。":
        "您好，您反馈的数量短缺问题我们已收到，正在核实，稍后回复您。",
    "您好，您反馈的规格问题我们已转交相关部门确认，会尽快给您处理意见。":
        "您好，您反馈的规格不符问题我们已收到，正在核实，稍后回复您。",
    "您好，您的退换需求已收到，我们会尽快安排专人对接处理。":
        "您好，您的退换需求我们已收到，正在核实，稍后回复您。",
    "您好，您反馈的问题我们已收到，我们会尽快核实并给您答复。":
        "您好，您反馈的问题我们已收到，正在核实，稍后回复您。",
    "您好，您反馈的加工问题已转交加工部门核查，会尽快给您答复。":
        "您好，您反馈的加工不符问题我们已收到，正在核实，稍后回复您。",
    "您好，您反馈的卫生问题我们高度重视，已立即转交品控部门处理，会尽快给您答复。":
        "您好，您反馈的异物卫生问题我们已收到，正在核实，稍后回复您。",
    "您好，您反馈的包装/资质问题我们已收到，正在核实并会尽快回复您。":
        "您好，您反馈的包装资质问题我们已收到，正在核实，稍后回复您。",
}


def normalize_std_reply(text):
    t = (text or "").strip()
    return LEGACY_STD_REPLIES.get(t, t)


class State:
    def __init__(self, db_path):
        self.db_path = db_path
        self.init_db()

    def _ensure_columns(self, conn):
        """轻量迁移：为既有 complaints 表补充新增列（幂等）。"""
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(complaints)").fetchall()}
        for col, ddl in [
            ("feedback_raw", "TEXT"), ("feedback_msg_id", "TEXT"),
            ("notified_at", "TEXT"), ("notified_msg_id", "TEXT"),
            ("notified_msg_pk", "INTEGER DEFAULT 0"),
        ]:
            if col not in cols:
                conn.execute(f"ALTER TABLE complaints ADD COLUMN {col} {ddl}")

    def init_db(self):
        with self.connect() as conn:
            conn.executescript(DDL)
            self._ensure_columns(conn)

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ---------- 通用 ----------
    def query_all(self, sql, params=()):
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def query_one(self, sql, params=()):
        with self.connect() as conn:
            r = conn.execute(sql, params).fetchone()
            return dict(r) if r else None

    def execute(self, sql, params=()):
        with self.connect() as conn:
            return conn.execute(sql, params)

    @staticmethod
    def now():
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # ---------- 群 ----------
    def upsert_group(self, chat_id, chat_name, customer_name=None):
        now = self.now()
        with self.connect() as conn:
            conn.execute("""
                INSERT INTO groups(chat_id, chat_name, customer_name, enabled, created_at, updated_at)
                VALUES(?,?,?,1,?,?)
                ON CONFLICT(chat_id) DO UPDATE SET
                  chat_name=excluded.chat_name, customer_name=COALESCE(excluded.customer_name, groups.customer_name),
                  updated_at=excluded.updated_at
            """, (chat_id, chat_name, customer_name, now, now))

    def get_groups(self, enabled_only=True):
        sql = "SELECT * FROM groups"
        if enabled_only:
            sql += " WHERE enabled=1"
        return self.query_all(sql)

    def get_group_by_name(self, name):
        return self.query_one("SELECT * FROM groups WHERE chat_name=?", (name,))

    def update_cursor(self, chat_id, cursor_time):
        self.execute("UPDATE groups SET last_cursor_time=?, updated_at=? WHERE chat_id=?",
                     (cursor_time, self.now(), chat_id))

    # ---------- 负责人私聊游标 ----------
    def get_private_cursor(self, chat_id):
        return self.query_one("SELECT * FROM private_cursors WHERE chat_id=?", (chat_id,))

    def ensure_private_cursor(self, chat_id, owner_name, start_time=None):
        """首次发现该负责人时初始化游标；默认从当前时刻开始，避免回扫历史闲聊。"""
        row = self.get_private_cursor(chat_id)
        if row:
            return row
        ts = start_time or self.now()
        self.execute("""
            INSERT OR IGNORE INTO private_cursors(chat_id, owner_name, last_cursor_time, updated_at)
            VALUES(?,?,?,?)
        """, (chat_id, owner_name, ts, self.now()))
        return self.get_private_cursor(chat_id)

    def update_private_cursor(self, chat_id, cursor_time):
        self.execute("UPDATE private_cursors SET last_cursor_time=?, updated_at=? WHERE chat_id=?",
                     (cursor_time, self.now(), chat_id))

    # ---------- 消息 ----------
    def message_exists(self, msg_id):
        return self.query_one("SELECT 1 FROM messages WHERE msg_id=?", (msg_id,)) is not None

    def insert_message(self, msg_id, chat_id, direction, sender, msg_type, content, send_time, complaint_id=None):
        try:
            self.execute("""
                INSERT INTO messages(msg_id, complaint_id, chat_id, direction, sender, msg_type, content, send_time, created_at)
                VALUES(?,?,?,?,?,?,?,?,?)
            """, (msg_id, complaint_id, chat_id, direction, sender, msg_type, content, send_time, self.now()))
            return True
        except sqlite3.IntegrityError:
            return False

    def get_messages_for_complaint(self, complaint_id):
        return self.query_all(
            "SELECT * FROM messages WHERE complaint_id=? OR (chat_id=? AND direction='outbound') ORDER BY send_time",
            (complaint_id, "")
        )

    def get_recent_messages(self, chat_id, since=None, limit=100):
        if since:
            return self.query_all(
                "SELECT * FROM messages WHERE chat_id=? AND send_time>=? ORDER BY send_time LIMIT ?",
                (chat_id, since, limit))
        return self.query_all(
            "SELECT * FROM messages WHERE chat_id=? ORDER BY send_time DESC LIMIT ?", (chat_id, limit))

    # ---------- 客诉 ----------
    def complaint_exists_by_source(self, msg_id):
        return self.query_one("SELECT 1 FROM complaints WHERE source_msg_id=?", (msg_id,)) is not None

    def get_complaint(self, complaint_id):
        return self.query_one("SELECT * FROM complaints WHERE complaint_id=?", (complaint_id,))

    def get_complaints(self, statuses=None, limit=200):
        if statuses:
            ph = ",".join("?" * len(statuses))
            return self.query_all(
                f"SELECT * FROM complaints WHERE status IN ({ph}) ORDER BY created_at DESC LIMIT ?",
                tuple(statuses) + (limit,))
        return self.query_all("SELECT * FROM complaints ORDER BY created_at DESC LIMIT ?", (limit,))

    def insert_complaint(self, data):
        cols = ",".join(data.keys())
        ph = ",".join("?" * len(data))
        try:
            self.execute(f"INSERT INTO complaints({cols}) VALUES({ph})", tuple(data.values()))
            return True
        except sqlite3.IntegrityError:
            return False

    def update_complaint(self, complaint_id, updates):
        if not updates:
            return
        sets = ",".join(f"{k}=?" for k in updates)
        self.execute(f"UPDATE complaints SET {sets} WHERE complaint_id=?",
                     tuple(updates.values()) + (complaint_id,))

    # ---------- 动作幂等 ----------
    def action_exists(self, key):
        return self.query_one("SELECT 1 FROM actions WHERE idempotency_key=?", (key,)) is not None

    def insert_action(self, key, tool_name, complaint_id, chat_id, content, result):
        try:
            self.execute("""
                INSERT INTO actions(idempotency_key, tool_name, complaint_id, chat_id, content, result, created_at)
                VALUES(?,?,?,?,?,?,?)
            """, (key, tool_name, complaint_id, chat_id, content,
                  json.dumps(result, ensure_ascii=False, default=str), self.now()))
            return True
        except sqlite3.IntegrityError:
            return False

    # ---------- 历史同类 ----------
    def query_similar(self, issue_type, exclude_id=None, limit=5):
        sql = "SELECT complaint_id, issue_type, summary, created_at FROM complaints WHERE issue_type=?"
        params = [issue_type]
        if exclude_id:
            sql += " AND complaint_id<>?"
            params.append(exclude_id)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        return self.query_all(sql, tuple(params))

    def insert_history_stat(self, dept_name, issue_type, complaint_id, occurred_at, month):
        self.execute("""
            INSERT INTO history_stats(dept_name, issue_type, complaint_id, occurred_at, month)
            VALUES(?,?,?,?,?)
        """, (dept_name, issue_type, complaint_id, occurred_at, month))

    # ---------- 基础数据初始化 ----------
    def seed_reference(self, cfg):
        now = self.now()
        with self.connect() as conn:
            for i, (name, kws) in enumerate(cfg.get("issue_keywords", {}).items()):
                conn.execute("""
                    INSERT INTO issue_types(type_name, keywords, sort_order) VALUES(?,?,?)
                    ON CONFLICT(type_name) DO UPDATE SET keywords=excluded.keywords
                """, (name, json.dumps(kws, ensure_ascii=False), i))
            for name, text in cfg.get("std_replies", {}).items():
                if not conn.execute("SELECT 1 FROM std_replies WHERE type_name=?", (name,)).fetchone():
                    conn.execute("INSERT INTO std_replies(type_name, reply_text, updated_at) VALUES(?,?,?)",
                                 (name, text, now))
            for d in cfg.get("departments", []):
                if not d.get("owner_name"):
                    continue
                if not conn.execute("SELECT 1 FROM departments WHERE dept_name=? AND owner_name=?",
                                    (d["dept_name"], d["owner_name"])).fetchone():
                    conn.execute("""
                        INSERT INTO departments(dept_name, owner_name, issue_types, enabled, updated_at)
                        VALUES(?,?,?,1,?)
                    """, (d["dept_name"], d["owner_name"],
                          json.dumps(d.get("issue_types", []), ensure_ascii=False), now))

    # ---------- 前端配置：群 ----------
    def get_cfg_groups(self):
        return self.query_all("SELECT * FROM cfg_groups ORDER BY id")

    def replace_cfg_groups(self, items):
        with self.connect() as conn:
            conn.execute("DELETE FROM cfg_groups")
            now = self.now()
            for g in items:
                conn.execute("""
                    INSERT INTO cfg_groups(chat_name, customer_name, enabled, chat_id, resolved, resolve_note, updated_at)
                    VALUES(?,?,?,?,?,?,?)
                """, (g["chat_name"], g.get("customer_name"), 1 if g.get("enabled", True) else 0,
                      g.get("chat_id") or None, 1 if g.get("chat_id") else 0,
                      g.get("resolve_note", ""), now))

    def update_cfg_group_resolve(self, chat_name, chat_id, note):
        self.execute("UPDATE cfg_groups SET chat_id=?, resolved=?, resolve_note=?, updated_at=? WHERE chat_name=?",
                     (chat_id, 1 if chat_id else 0, note or "", self.now(), chat_name))

    # ---------- 前端配置：部门负责人 ----------
    def get_cfg_departments(self):
        return self.query_all("SELECT * FROM cfg_departments ORDER BY id")

    def replace_cfg_departments(self, items):
        # 前端不展示/不提交 owner_userid；同部门同负责人保存时保留已解析的 userid，
        # 只有改名（或新增负责人）才清空，避免每次保存后私聊负责人失效。
        prev = {(r["dept_name"], r["owner_name"]): r.get("owner_userid")
                for r in self.get_cfg_departments()}
        with self.connect() as conn:
            conn.execute("DELETE FROM cfg_departments")
            now = self.now()
            for d in items:
                uid = d.get("owner_userid") or prev.get((d["dept_name"], d["owner_name"]))
                conn.execute("""
                    INSERT INTO cfg_departments(dept_name, owner_name, owner_userid, resolved, enabled, updated_at)
                    VALUES(?,?,?,?,?,?)
                """, (d["dept_name"], d["owner_name"], uid or None,
                      1 if uid else 0, 1 if d.get("enabled", True) else 0, now))

    def update_cfg_dept_resolve(self, dept_name, owner_name, userid, note=None):
        self.execute("""
            UPDATE cfg_departments SET owner_userid=?, resolved=?, updated_at=?
            WHERE dept_name=? AND owner_name=?
        """, (userid, 1 if userid else 0, self.now(), dept_name, owner_name))

    # ---------- 前端配置：问题类别 -> 责任部门 ----------
    def get_cfg_issue_depts(self):
        return self.query_all("SELECT * FROM cfg_issue_dept ORDER BY sort_order, id")

    def replace_cfg_issue_depts(self, issue_depts, keywords, replies):
        """issue_depts: [{issue_type, dept_name}]; keywords/replies: {issue_type: ...}"""
        now = self.now()
        with self.connect() as conn:
            conn.execute("DELETE FROM cfg_issue_dept")
            conn.execute("DELETE FROM cfg_issue_keywords")
            conn.execute("DELETE FROM cfg_std_replies")
            for i, m in enumerate(issue_depts):
                conn.execute("""
                    INSERT OR IGNORE INTO cfg_issue_dept(issue_type, dept_name, sort_order)
                    VALUES(?,?,?)
                """, (m["issue_type"], m["dept_name"], m.get("sort_order", i)))
            for it, kws in keywords.items():
                conn.execute("INSERT OR REPLACE INTO cfg_issue_keywords(issue_type, keywords) VALUES(?,?)",
                             (it, json.dumps(kws, ensure_ascii=False)))
            for it, txt in replies.items():
                conn.execute("INSERT OR REPLACE INTO cfg_std_replies(issue_type, reply_text) VALUES(?,?)",
                             (it, normalize_std_reply(txt)))

    # ---------- 前端配置：设置 ----------
    def get_cfg_settings(self):
        return {r["key"]: r["value"] for r in self.query_all("SELECT key, value FROM cfg_settings")}

    def set_cfg_settings(self, kv):
        with self.connect() as conn:
            for k, v in kv.items():
                conn.execute("INSERT OR REPLACE INTO cfg_settings(key, value, updated_at) VALUES(?,?,?)",
                             (k, v, self.now()))

    # ---------- 装配为运行时配置 ----------
    def effective_config(self, base_cfg):
        """用 cfg_* 表覆盖 config.yaml 的对应字段，返回新 cfg 字典。"""
        cfg = dict(base_cfg)

        # 群：前端配置为唯一真相源（空则监控 0 个群，不回退 yaml）
        gg = self.get_cfg_groups()
        cfg["groups"] = [{"chat_name": g["chat_name"], "chat_id": g.get("chat_id"),
                          "customer_name": g.get("customer_name"),
                          "enabled": bool(g["enabled"])} for g in gg if g["enabled"]]

        # 部门负责人
        gd = self.get_cfg_departments()
        if gd:
            # 前端保存可能不提交 owner_userid：回退读取运行时 departments 已解析的 userid
            runtime_owner = {
                (r["dept_name"], r["owner_name"]): r["owner_userid"]
                for r in self.query_all(
                    "SELECT dept_name, owner_name, owner_userid FROM departments "
                    "WHERE owner_userid IS NOT NULL AND owner_userid<>''")
            }
            depts = []
            for d in gd:
                if not d["enabled"]:
                    continue
                # 该部门负责的问题类型：从 cfg_issue_dept 反查
                rows = self.query_all("SELECT issue_type FROM cfg_issue_dept WHERE dept_name=?",
                                      (d["dept_name"],))
                uid = d.get("owner_userid") or runtime_owner.get((d["dept_name"], d["owner_name"]))
                depts.append({"dept_name": d["dept_name"], "owner_name": d["owner_name"],
                              "owner_userid": uid,
                              "issue_types": [r["issue_type"] for r in rows]})
            cfg["departments"] = depts

        # 问题类型关键词：config.yaml 内置关键词作为基础，与前端配置（cfg_issue_keywords）取并集。
        # 这样旧页面保存时不会把代码里新增的安全关键词（如 蚯蚓/虫）覆盖丢失。
        kw_rows = self.query_all("SELECT * FROM cfg_issue_keywords")
        if kw_rows:
            base_kw = cfg.get("issue_keywords", {}) or {}
            db_kw = {r["issue_type"]: json.loads(r["keywords"] or "[]") for r in kw_rows}
            merged = {}
            for it in list(base_kw.keys()) + [k for k in db_kw if k not in base_kw]:
                merged[it] = list(dict.fromkeys(list(base_kw.get(it, [])) + list(db_kw.get(it, []))))
            cfg["issue_keywords"] = merged

        # 标准回复
        rp_rows = self.query_all("SELECT * FROM cfg_std_replies")
        if rp_rows:
            cfg["std_replies"] = {r["issue_type"]: normalize_std_reply(r["reply_text"])
                                  for r in rp_rows}

        # 高级设置（管理员、时间参数、安全开关）已从前端移除，
        # 这些值统一由 config.yaml 维护，此处不再用 cfg_settings 覆盖。

        return cfg
