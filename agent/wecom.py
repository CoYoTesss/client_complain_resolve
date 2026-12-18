"""企业微信 CLI 封装：列群、拉消息、下载媒体、发消息、查联系人。"""
import os
import subprocess
import json
from datetime import datetime, timedelta
from pathlib import Path

CLI = r"C:\Users\Admin\.workbuddy\binaries\node\cli-connector-packages\node_modules\@wecom\cli\node_modules\@wecom\cli-win32-x64\bin\wecom-cli.exe"
if not os.path.exists(CLI):
    CLI = r"C:\Users\Admin\.workbuddy\binaries\node\cli-connector-packages\wecom-cli.cmd"


class AuthorizationExpired(Exception):
    pass


def _run(args, timeout=60):
    env = os.environ.copy()
    cmd = [CLI] + args
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, env=env)
    out = (p.stdout or "").strip()
    # CLI 有时在 JSON 前打印提示，截取第一个 { 开始
    idx = out.find("{")
    if idx < 0:
        raise RuntimeError(f"CLI 无 JSON 输出: {out[:200]} / stderr={p.stderr[:200]}")
    try:
        data = json.loads(out[idx:])
    except json.JSONDecodeError as e:
        raise RuntimeError(f"CLI 输出解析失败: {out[:300]}") from e

    errcode = data.get("errcode")
    if errcode:
        errmsg = str(data.get("errmsg", ""))
        if errcode == 850003 or "authorization expired" in errmsg:
            raise AuthorizationExpired(errmsg)
        raise RuntimeError(f"CLI 错误 {errcode}: {errmsg[:200]}")
    return data


def list_groups(begin_time=None, end_time=None):
    if end_time is None:
        end_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if begin_time is None:
        # 接口硬限制最近 7 天，边界卡得严，收窄到 6 天更稳
        begin_time = (datetime.now() - timedelta(days=6)).strftime("%Y-%m-%d %H:%M:%S")
    data = _run(["chat", "groups", "list", "--json",
                 json.dumps({"begin_time": begin_time, "end_time": end_time}, ensure_ascii=False)])
    return data.get("chats", [])


def resolve_group_by_name(name, days=6):
    """按群名精确匹配，返回 chat_id。"""
    begin = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    end = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for g in list_groups(begin, end):
        if g.get("chat_name") == name:
            return g.get("chat_id")
    return None


def list_messages(chat_id, begin_time, end_time=None, page_count=5):
    if end_time is None:
        end_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    data = _run(["chat", "messages", "list", "--json",
                 json.dumps({"chat_id": chat_id, "begin_time": begin_time, "end_time": end_time},
                            ensure_ascii=False),
                 "--page-count", str(page_count)])
    return data.get("messages", [])


def get_media(media_id, output_dir):
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    data = _run(["message", "files", "get", "--media-id", media_id,
                 "--output-dir", output_dir], timeout=120)
    return data


def search_contact(keyword):
    data = _run(["contact", "users", "search", "--json",
                 json.dumps({"keywords": [keyword]}, ensure_ascii=False)])
    return data.get("users", [])


def resolve_userid(name):
    """按姓名/别名/拼音精确或首个匹配解析 userid。"""
    users = search_contact(name)
    if not users:
        return None
    for u in users:
        if u.get("name") == name or u.get("alias") == name:
            return u.get("userid")
    return users[0].get("userid")


def send_text(chat_id, content, at_userid=None, at_name=None):
    """单聊传 userid，群聊传 chat_id。

    @成员：本 CLI 通道下 <@userid> 不会被渲染，会原样显示成一串代码(userid)，
    因此一律用纯文本 @姓名 显示真实用户名。绝不把 userid 写进正文。
    """
    text = content
    display = (at_name or "").strip()
    if display:
        text = f"@{display} {text}"
    # 没有姓名时不拼任何 @，避免把 userid 当代码发出去
    return _run(["message", "send", "--json",
                 json.dumps({"chat_id": chat_id, "msg_type": "text",
                             "text": {"content": text[:2048]}}, ensure_ascii=False)])


def send_markdown(chat_id, content):
    return _run(["message", "aibot", "send", "--json",
                 json.dumps({"chat_id": chat_id, "msg_type": "markdown",
                             "markdown": {"content": content[:20480]}}, ensure_ascii=False)])
