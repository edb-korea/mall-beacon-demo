#!/usr/bin/env python3
"""
데모 상태 점검: 적재 속도, 샤드/레플리카 분포, MV 반영 지연, 현재 혼잡 구역 Top 5

  python3 tools/status.py
  python3 tools/status.py --watch 5     # 5초마다 갱신
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from common import load_env, env, ch_hosts  # noqa: E402

import clickhouse_connect  # noqa: E402

QUERIES = [
    ("최근 10초 적재 (rows/s)",
     "SELECT round(count() / 10, 1) FROM mall.beacon_events WHERE ts >= now64(3) - INTERVAL 10 SECOND"),
    ("전체 이벤트 / 방문객",
     "SELECT formatReadableQuantity(count()) || ' rows / ' || toString(uniq(visitor_id)) || ' visitors' FROM mall.beacon_events"),
    ("원천 최신 시각 vs MV(visitor_state) 최신 시각",
     "SELECT toString((SELECT max(ts) FROM mall.beacon_events)) || '  vs  ' || toString((SELECT max(last_ts) FROM mall.visitor_state))"),
]


def main():
    load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("--watch", type=int, default=0)
    a = ap.parse_args()
    c = clickhouse_connect.get_client(host=ch_hosts()[0], port=int(env("CH_HTTP_PORT", "8123")),
                                      username=env("CH_USER", "default"), password=env("CH_PASSWORD", ""))
    while True:
        print("=" * 72)
        for title, q in QUERIES:
            print(f"{title:<40} {c.query(q).result_rows[0][0]}")
        k = c.query("SELECT * FROM mall.v_kpi_live").result_rows[0]
        print(f"{'KPI 현재/오늘/평균체류(분)/1인당매장':<40} {k[0]} / {k[1]} / {k[2]} / {k[3]}")
        print("\n[샤드·레플리카별 원천 행 수]  (같은 샤드의 두 레플리카는 값이 같아야 정상)")
        rows = c.query("SELECT getMacro('shard') AS shard, hostName() AS host, tcpPort() AS port, count() "
                       "FROM clusterAllReplicas('" + env("CH_CLUSTER", "paul") + "', mall.beacon_events_local) "
                       "GROUP BY shard, host, port ORDER BY shard, host").result_rows
        for r in rows:
            print(f"  shard {r[0]}  {r[1]}:{r[2]}  {r[3]:,}")
        print("\n[지금 가장 붐비는 구역 Top 5]")
        for r in c.query("SELECT zone_label, visitors_now, density_per_100m2 FROM mall.v_zone_live "
                         "ORDER BY visitors_now DESC LIMIT 5").result_rows:
            print(f"  {r[0]:<24} {r[1]:>4}명  ({r[2]}명/100㎡)")
        if not a.watch:
            break
        time.sleep(a.watch)


if __name__ == "__main__":
    main()
