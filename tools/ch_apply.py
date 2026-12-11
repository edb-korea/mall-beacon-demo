#!/usr/bin/env python3
"""
sql/*.sql 을 순서대로 ClickHouse 에 적용한다.

  * ${VAR} 를 .env / 환경변수 값으로 치환 (CH_CLUSTER, CH_USER, CH_PASSWORD, RO_USER, RO_PASSWORD ...)
  * 줄 끝의 ';' 기준으로 문장을 나눠 하나씩 실행 (ON CLUSTER DDL 은 분산 DDL 큐를 통해 전 노드에 반영)

사용 예)
  python3 tools/ch_apply.py                      # 01~06 전체 적용
  python3 tools/ch_apply.py sql/05_superset_views.sql
  python3 tools/ch_apply.py --drop               # 99_drop_all.sql
  python3 tools/ch_apply.py --truncate           # 90_truncate_data.sql
  python3 tools/ch_apply.py --dry-run            # 치환된 SQL 만 출력
"""
import argparse
import re
import string
import sys

sys.path.insert(0, __import__("os").path.dirname(__file__))
from common import ROOT, load_env, env, ch_hosts  # noqa: E402

DEFAULT_FILES = [
    "01_database_functions.sql",
    "02_zones.sql",
    "03_raw_events.sql",
    "04_materialized_views.sql",
    "05_superset_views.sql",
    "06_readonly_user.sql",
]


def split_statements(sql: str):
    # 주석만 있는 줄 제거 후, 줄 끝 ';' 로 분리
    body = "\n".join(l for l in sql.splitlines() if not l.strip().startswith("--"))
    for stmt in re.split(r";\s*$", body, flags=re.M):
        if stmt.strip():
            yield stmt.strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    ap.add_argument("--drop", action="store_true")
    ap.add_argument("--truncate", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--env", default=None, help=".env 경로")
    a = ap.parse_args()
    load_env(a.env)

    if a.drop:
        files = [ROOT / "sql/99_drop_all.sql"]
    elif a.truncate:
        files = [ROOT / "sql/90_truncate_data.sql"]
    elif a.files:
        files = a.files
    else:
        files = [ROOT / "sql" / f for f in DEFAULT_FILES]

    mapping = {
        "CH_CLUSTER": env("CH_CLUSTER", "paul"),
        "CH_USER": env("CH_USER", "default"),
        "CH_PASSWORD": env("CH_PASSWORD", ""),
        "RO_USER": env("RO_USER", "mall_ro"),
        "RO_PASSWORD": env("RO_PASSWORD", "mall_ro_pw"),
    }

    client = None
    if not a.dry_run:
        import clickhouse_connect
        host = ch_hosts()[0]
        client = clickhouse_connect.get_client(
            host=host, port=int(env("CH_HTTP_PORT", "8123")),
            username=mapping["CH_USER"], password=mapping["CH_PASSWORD"],
            send_receive_timeout=300,
        )
        print(f"connected: {host} / ClickHouse {client.server_version}")

    for f in files:
        sql = string.Template(open(f, encoding="utf-8").read()).safe_substitute(mapping)
        print(f"\n=== {f}")
        for stmt in split_statements(sql):
            head = " ".join(stmt.split()[:6])
            if a.dry_run:
                print(stmt + ";\n")
                continue
            try:
                client.command(stmt, settings={"distributed_ddl_task_timeout": 300})
                print(f"  OK   {head} ...")
            except Exception as e:  # noqa: BLE001
                print(f"  FAIL {head} ...\n       {str(e).splitlines()[0][:400]}")
                sys.exit(1)
    print("\ndone.")


if __name__ == "__main__":
    main()
