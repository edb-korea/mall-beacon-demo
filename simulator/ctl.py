#!/usr/bin/env python3
"""
실행 중인 시뮬레이터 제어 (control.json 갱신 → 시뮬레이터가 5초 안에 반영)

  python3 simulator/ctl.py status
  python3 simulator/ctl.py rate 40                 # 분당 입장 40명
  python3 simulator/ctl.py hotspot 2F-S03 8        # 2F SPA 패션 타임세일 (인기도 x8)
  python3 simulator/ctl.py clear                   # 핫스팟 해제, 유입 기본값(20)
"""
import json
import sys
from pathlib import Path

CTL = Path(__file__).resolve().parent / "control.json"


def load():
    try:
        return json.loads(CTL.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"arrival_per_min": 20, "hotspot": None}


def save(cfg):
    CTL.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    print(f"{CTL} ← {json.dumps(cfg, ensure_ascii=False)}")


def main():
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        return
    cmd, cfg = sys.argv[1], load()
    if cmd == "status":
        print(json.dumps(cfg, ensure_ascii=False, indent=2))
        return
    if cmd == "rate":
        cfg["arrival_per_min"] = float(sys.argv[2])
    elif cmd == "hotspot":
        cfg["hotspot"] = {"zone_id": sys.argv[2], "boost": float(sys.argv[3]) if len(sys.argv) > 3 else 6}
    elif cmd == "clear":
        cfg = {"arrival_per_min": 20, "hotspot": None}
    else:
        raise SystemExit(f"unknown command: {cmd}")
    save(cfg)


if __name__ == "__main__":
    main()
