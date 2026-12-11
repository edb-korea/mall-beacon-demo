"""공통 설정 로더: .env (KEY=VALUE) -> os.environ. 외부 의존성 없이 동작."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_env(path=None):
    p = Path(path) if path else ROOT / ".env"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def env(key, default=None):
    return os.environ.get(key, default)


def ch_hosts():
    return [h.strip() for h in env("CH_HOSTS", "127.0.0.1").split(",") if h.strip()]
