"""配置管理：读取 .env 与 config.yaml，提供全局配置对象。"""
import os
import sys
from pathlib import Path
import yaml

BASE_DIR = Path(__file__).resolve().parent


def _load_env():
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


_load_env()

_config_cache = None


def load_config():
    global _config_cache
    if _config_cache is not None:
        return _config_cache
    path = BASE_DIR / "config.yaml"
    with open(path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}

    cfg["api_key"] = os.environ.get("DEEPSEEK_API_KEY", "")
    cfg["base_url"] = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    cfg["model"] = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")

    cfg["db_path"] = str(BASE_DIR / cfg.get("db_file", "complaints.db"))
    cfg["media_dir"] = str(BASE_DIR / cfg.get("media_dir", "media"))
    cfg["log_dir"] = str(BASE_DIR / cfg.get("log_dir", "logs"))
    cfg["report_dir"] = str(BASE_DIR / cfg.get("report_dir", "月报"))

    for d in (cfg["media_dir"], cfg["log_dir"], cfg["report_dir"]):
        os.makedirs(d, exist_ok=True)

    # 用前端配置（SQLite cfg_* 表）覆盖 yaml 默认值
    try:
        from state import State
        _st = State(cfg["db_path"])
        cfg = _st.effective_config(cfg)
    except Exception as e:
        print(f"[WARN] 读取数据库配置失败，使用 config.yaml: {e}", file=sys.stderr)

    if not cfg["api_key"]:
        print("[FATAL] DEEPSEEK_API_KEY 未设置，请检查 agent/.env", file=sys.stderr)
        sys.exit(1)

    _config_cache = cfg
    return cfg


def reload_config():
    global _config_cache
    _config_cache = None
    return load_config()


if __name__ == "__main__":
    c = load_config()
    print("model:", c["model"])
    print("db:", c["db_path"])
    print("groups:", len(c.get("groups", [])))
