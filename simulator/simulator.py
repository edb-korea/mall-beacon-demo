#!/usr/bin/env python3
"""
대형 쇼핑몰 BLE 비콘 측위 시뮬레이터 -> ClickHouse (mall.beacon_events)

  * 몰 레이아웃은 ClickHouse 의 mall.zones VIEW 를 읽어서 구성 (SQL 이 Single Source of Truth)
  * 방문객은 1F 아트리움(정문)에서 등장 → 매장 3~7곳 방문 → 1F 아트리움으로 돌아가 퇴장
  * 층간 이동은 서측/동측 에스컬레이터 (층당 탑승 12초)
  * 1초마다 방문객 위치에 가우시안 오차(기본 σ=0.8m)를 섞어 적재
  * 다음 매장 선택 = 인기도 x 카테고리 연관도 x 거리 감쇠 x (선택)핫스팟 부스트
    → 매장 간 흐름/관계 그래프에 의미 있는 패턴이 생김

사용 예)
  python3 simulator/simulator.py                         # 실시간 (분당 20명 입장)
  python3 simulator/simulator.py --backfill-minutes 30   # 최근 30분치를 빠르게 채운 뒤 실시간 진행
  python3 simulator/simulator.py --arrival-per-min 40 --max-visitors 600
  python3 simulator/simulator.py --control-file simulator/control.json   # 실행 중 유입량/핫스팟 변경
"""
import argparse
import json
import math
import os
import random
import signal
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from common import load_env, env, ch_hosts  # noqa: E402

import clickhouse_connect  # noqa: E402

# ---------------------------------------------------------------- 몰 상수
WIDTH, HEIGHT = 120.0, 60.0
BAND_Y = (20.0, 40.0)                 # 공용 통로(복도/아트리움/에스컬레이터) y 범위
ESCALATOR_X = {"W": 42.0, "E": 78.0}  # 서측/동측 에스컬레이터 중심 x
RIDE_SECONDS = 12                     # 층당 에스컬레이터 탑승 시간
ENTRANCE = (60.0, 30.0)               # 1F 아트리움 중심

# 카테고리 연관도 (이전 매장 카테고리 -> 다음 매장 카테고리 선호 배수)
AFFINITY = {
    "Beauty":        {"Beauty": 1.6, "Accessory": 1.5, "Fashion": 1.3, "Food": 1.0},
    "Accessory":     {"Beauty": 1.4, "Accessory": 1.2, "Fashion": 1.5},
    "Fashion":       {"Fashion": 1.8, "Accessory": 1.3, "Sports": 1.2, "Food": 1.1},
    "Sports":        {"Sports": 1.8, "Fashion": 1.3, "Food": 1.1},
    "Kids":          {"Kids": 2.0, "Food": 1.4, "Entertainment": 1.3, "Living": 1.2},
    "Food":          {"Entertainment": 1.8, "Living": 1.2, "Food": 0.4},
    "Entertainment": {"Food": 2.0, "Entertainment": 0.6},
    "Living":        {"Living": 1.6, "Kids": 1.2, "Food": 1.2},
}
# 카테고리별 매장 체류 시간(초) 범위
DWELL = {
    "Food": (150, 420), "Entertainment": (120, 360), "Fashion": (60, 240), "Sports": (60, 220),
    "Beauty": (50, 200), "Accessory": (40, 160), "Kids": (60, 220), "Living": (50, 200),
}


class Zone:
    def __init__(self, r):
        (self.zone_id, self.floor, self.name, self.ztype, self.category,
         self.x0, self.y0, self.x1, self.y1, self.door_x, self.door_y, self.popularity) = r
        self.floor = int(self.floor)
        self.cx = (self.x0 + self.x1) / 2

    def random_point(self, margin=2.0):
        return (random.uniform(self.x0 + margin, self.x1 - margin),
                random.uniform(self.y0 + margin, self.y1 - margin))


# ---------------------------------------------------------------- 방문객
class Visitor:
    __slots__ = ("vid", "mac", "floor", "x", "y", "lane_y", "speed", "plan", "targets_left",
                 "visited", "prev_cat", "current_store", "exiting", "done", "act_state")

    def __init__(self, vid, n_stores):
        self.vid = vid
        self.mac = "AC:23:3F:%02X:%02X:%02X" % (random.randrange(256), random.randrange(256), random.randrange(256))
        self.floor = 1
        self.x, self.y = ENTRANCE[0] + random.uniform(-8, 8), ENTRANCE[1] + random.uniform(-6, 6)
        self.lane_y = random.uniform(25.0, 35.0)       # 사람마다 다른 보행 레인
        self.speed = random.uniform(0.9, 1.4)          # m/s
        self.plan = []                                 # [(kind, args...)]
        self.targets_left = n_stores
        self.visited = set()
        self.prev_cat = None
        self.current_store = None
        self.exiting = False
        self.done = False
        self.act_state = None


class Mall:
    def __init__(self, zones):
        self.zones = zones
        self.stores = [z for z in zones if z.ztype == "store"]
        self.by_id = {z.zone_id: z for z in zones}
        # 비콘: 층마다 12m x 10m 격자 (x 6..114, y 5..55)
        self.beacons = [(f, bx, by, "B%d-%02d%02d" % (f, i, j))
                        for f in (1, 2, 3)
                        for i, bx in enumerate(range(6, 120, 12))
                        for j, by in enumerate(range(5, 60, 10))]

    def nearest_beacon(self, floor, x, y):
        best, bd = None, 1e9
        for f, bx, by, bid in self.beacons:
            if f != floor:
                continue
            d = (bx - x) ** 2 + (by - y) ** 2
            if d < bd:
                best, bd = bid, d
        return best, math.sqrt(bd)


# ---------------------------------------------------------------- 동선 계획
def plan_route(v, mall, tgt_floor, tgt_point, tgt_door=None):
    """현재 위치 → (층 이동) → 목표 지점까지의 waypoint/action 목록"""
    acts = []
    f, px = v.floor, v.x
    # 매장 안이면 출입문으로 나와서 통로 레인으로
    if v.current_store is not None:
        s = v.current_store
        acts.append(("walk", f, s.door_x, s.door_y))
        acts.append(("walk", f, s.door_x, v.lane_y))
        px = s.door_x
    elif not (BAND_Y[0] < v.y < BAND_Y[1]):
        acts.append(("walk", f, v.x, v.lane_y))
    # 층 이동: 현재 x 와 목표 x 를 고려해 가까운 에스컬레이터 선택
    tx = tgt_door[0] if tgt_door else tgt_point[0]
    while f != tgt_floor:
        side = min(ESCALATOR_X, key=lambda k: abs(px - ESCALATOR_X[k]) + abs(tx - ESCALATOR_X[k]))
        ex = ESCALATOR_X[side]
        acts.append(("walk", f, ex - 4, v.lane_y))
        nf = f + 1 if tgt_floor > f else f - 1
        acts.append(("ride", f, nf, ex))
        f, px = nf, ex + 4
    if tgt_door:
        acts.append(("walk", f, tgt_door[0], v.lane_y))
        acts.append(("walk", f, tgt_door[0], tgt_door[1]))
    acts.append(("walk", f, tgt_point[0], tgt_point[1]))
    return acts


def choose_next_store(v, mall, hotspot):
    cand = [s for s in mall.stores if s.zone_id not in v.visited]
    if not cand:
        return None
    weights = []
    for s in cand:
        w = s.popularity
        if v.prev_cat:
            w *= AFFINITY.get(v.prev_cat, {}).get(s.category, 1.0)
        dist = abs(s.cx - v.x) + abs(s.floor - v.floor) * 70     # 층 이동은 70m 상당 비용
        w *= math.exp(-dist / 160.0)
        if hotspot and s.zone_id == hotspot.get("zone_id"):
            w *= float(hotspot.get("boost", 5))
        weights.append(w)
    return random.choices(cand, weights=weights, k=1)[0]


def next_plan(v, mall, hotspot, dwell_scale):
    if v.exiting:
        v.done = True
        return
    if v.targets_left > 0:
        s = choose_next_store(v, mall, hotspot)
        if s is not None:
            v.plan = plan_route(v, mall, s.floor, s.random_point(), (s.door_x, s.door_y))
            lo, hi = DWELL.get(s.category, (60, 200))
            v.plan.append(("dwell", s, random.uniform(lo, hi) * dwell_scale))
            v.targets_left -= 1
            v.visited.add(s.zone_id)
            v.prev_cat = s.category
            return
    # 퇴장: 1F 아트리움으로
    v.exiting = True
    v.plan = plan_route(v, mall, 1, (ENTRANCE[0] + random.uniform(-6, 6), ENTRANCE[1] + random.uniform(-5, 5)))


def step(v, mall, hotspot, dwell_scale, dt=1.0):
    """1초 진행"""
    budget = dt
    guard = 0
    while budget > 1e-6 and not v.done and guard < 20:
        guard += 1
        if not v.plan:
            next_plan(v, mall, hotspot, dwell_scale)
            continue
        act = v.plan[0]
        kind = act[0]
        if kind == "walk":
            _, f, tx, ty = act
            v.floor = f
            dx, dy = tx - v.x, ty - v.y
            d = math.hypot(dx, dy)
            reach = v.speed * budget
            if d <= reach:
                v.x, v.y = tx, ty
                budget -= d / v.speed
                v.plan.pop(0)
                if len(v.plan) and v.plan[0][0] == "dwell":
                    v.current_store = v.plan[0][1]
            else:
                v.x += dx / d * reach
                v.y += dy / d * reach
                budget = 0
            if v.current_store is not None and kind == "walk" and v.plan and v.plan[0][0] != "dwell":
                # 매장을 벗어나는 중
                s = v.current_store
                if not (s.x0 <= v.x <= s.x1 and s.y0 <= v.y <= s.y1):
                    v.current_store = None
        elif kind == "ride":
            _, f0, f1, ex = act
            st = v.act_state or {"t": 0.0}
            st["t"] += budget
            prog = min(st["t"] / RIDE_SECONDS, 1.0)
            v.x = ex - 4 + 8 * prog                     # 에스컬레이터 위를 x 방향으로 이동
            v.y = 26.0 if f1 > f0 else 34.0             # 상행/하행 라인
            v.floor = f0 if prog < 0.5 else f1
            budget = 0
            if prog >= 1.0:
                v.act_state = None
                v.plan.pop(0)
            else:
                v.act_state = st
        elif kind == "dwell":
            _, s, remain = act
            v.current_store = s
            st = v.act_state or {"tx": v.x, "ty": v.y, "next": 0.0}
            st["next"] -= budget
            if st["next"] <= 0:                          # 매장 안 둘러보기: 8~20초마다 새 지점
                st["tx"], st["ty"] = s.random_point()
                st["next"] = random.uniform(8, 20)
            dx, dy = st["tx"] - v.x, st["ty"] - v.y
            d = math.hypot(dx, dy)
            step_m = min(d, 0.5 * budget)
            if d > 1e-6:
                v.x += dx / d * step_m
                v.y += dy / d * step_m
            remain -= budget
            budget = 0
            if remain <= 0:
                v.act_state = None
                v.plan.pop(0)
            else:
                v.plan[0] = ("dwell", s, remain)
                v.act_state = st


# ---------------------------------------------------------------- ClickHouse
COLUMNS = ["ts", "visitor_id", "device_id", "floor", "x", "y", "accuracy_m", "beacon_id", "rssi"]


class Sink:
    def __init__(self, hosts, port, user, password):
        self.clients = []
        for h in hosts:
            try:
                c = clickhouse_connect.get_client(host=h, port=port, username=user, password=password,
                                                  database="mall", send_receive_timeout=60)
                self.clients.append((h, c))
            except Exception as e:  # noqa: BLE001
                print(f"[warn] {h} 접속 실패: {e}")
        if not self.clients:
            raise SystemExit("ClickHouse 에 접속할 수 없습니다")
        self.i = 0

    def query_zones(self):
        _, c = self.clients[0]
        rs = c.query("SELECT zone_id, floor, zone_name, zone_type, category, x_min, y_min, x_max, y_max, "
                     "door_x, door_y, popularity FROM mall.zones ORDER BY zone_id")
        return [Zone(r) for r in rs.result_rows]

    def insert(self, rows):
        if not rows:
            return
        for _ in range(len(self.clients)):
            h, c = self.clients[self.i % len(self.clients)]
            self.i += 1
            try:
                # distributed_foreground_insert=1 : Distributed → 샤드 전송까지 동기로 끝내서 즉시 조회 가능
                c.insert("beacon_events", rows, column_names=COLUMNS,
                         settings={"distributed_foreground_insert": 1})
                return
            except Exception as e:  # noqa: BLE001
                print(f"[warn] insert via {h} 실패, 다음 노드 시도: {str(e)[:200]}")
        print("[error] 모든 노드 insert 실패 - 이번 배치 버림")


# ---------------------------------------------------------------- main loop
def load_control(path, args):
    if not path or not os.path.exists(path):
        return
    try:
        cfg = json.load(open(path, encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        print(f"[warn] control file 파싱 실패: {e}")
        return
    changed = []
    if "arrival_per_min" in cfg and float(cfg["arrival_per_min"]) != args.arrival_per_min:
        args.arrival_per_min = float(cfg["arrival_per_min"])
        changed.append(f"arrival_per_min={args.arrival_per_min}")
    hs = cfg.get("hotspot") or None
    if hs and not hs.get("zone_id"):
        hs = None
    if hs != args.hotspot:
        args.hotspot = hs
        changed.append(f"hotspot={hs}")
    if changed:
        print("[control] " + ", ".join(changed))


def main():
    load_env()
    ap = argparse.ArgumentParser(description="Mall BLE beacon simulator")
    ap.add_argument("--hosts", default=",".join(ch_hosts()))
    ap.add_argument("--port", type=int, default=int(env("CH_HTTP_PORT", "8123")))
    ap.add_argument("--user", default=env("CH_USER", "default"))
    ap.add_argument("--password", default=env("CH_PASSWORD", ""))
    ap.add_argument("--arrival-per-min", type=float, default=20.0, help="분당 평균 입장 인원 (Poisson)")
    ap.add_argument("--max-visitors", type=int, default=500, help="동시 체류 상한")
    ap.add_argument("--min-stores", type=int, default=3)
    ap.add_argument("--max-stores", type=int, default=7)
    ap.add_argument("--dwell-scale", type=float, default=1.0, help="매장 체류 시간 배수 (시연용으로 0.5 등)")
    ap.add_argument("--noise", type=float, default=0.8, help="측위 오차 σ (m)")
    ap.add_argument("--initial-visitors", type=int, default=0, help="시작 시 몰 안에 미리 배치할 인원")
    ap.add_argument("--backfill-minutes", type=int, default=0, help="시작 전에 최근 N분 데이터를 빠르게 생성")
    ap.add_argument("--duration", type=int, default=0, help="실시간 실행 시간(초), 0=무한")
    ap.add_argument("--control-file", default=None, help="JSON: {arrival_per_min, hotspot:{zone_id,boost}}")
    ap.add_argument("--hotspot", default=None, help="예: 2F-S03 (해당 매장 인기도 x5)")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--dry-run", action="store_true", help="적재하지 않고 통계만 출력")
    args = ap.parse_args()
    args.hotspot = {"zone_id": args.hotspot, "boost": 5} if args.hotspot else None
    if args.seed is not None:
        random.seed(args.seed)

    sink = Sink([h for h in args.hosts.split(",") if h], args.port, args.user, args.password)
    zones = sink.query_zones()
    if len(zones) != 45:
        print(f"[warn] mall.zones 행 수가 45가 아님: {len(zones)}")
    mall = Mall(zones)
    print(f"layout loaded: {len(zones)} zones, {len(mall.stores)} stores, {len(mall.beacons)} beacons")

    stop = {"flag": False}
    signal.signal(signal.SIGINT, lambda *_: stop.update(flag=True))
    signal.signal(signal.SIGTERM, lambda *_: stop.update(flag=True))

    # 방문객 id: 실행 시작 시각 기반 prefix + 일련번호 → 재시작해도 겹치지 않음
    id_base = (int(time.time()) % 10_000_000) * 100_000
    seq = {"n": 0}
    visitors = []

    def spawn(k):
        for _ in range(k):
            if len(visitors) >= args.max_visitors:
                return
            seq["n"] += 1
            visitors.append(Visitor(id_base + seq["n"], random.randint(args.min_stores, args.max_stores)))

    def tick(sim_ts):
        """1초 시뮬레이션 + 측위 레코드 생성"""
        lam = args.arrival_per_min / 60.0
        # Poisson 도착 (Knuth)
        L, k, p = math.exp(-lam), 0, 1.0
        while True:
            p *= random.random()
            if p <= L:
                break
            k += 1
        spawn(k)
        rows = []
        for v in visitors:
            step(v, mall, args.hotspot, args.dwell_scale)
            if v.done:
                continue
            nx = v.x + random.gauss(0, args.noise)
            ny = v.y + random.gauss(0, args.noise)
            bid, bd = mall.nearest_beacon(v.floor, nx, ny)
            rssi = int(-59 - 20 * math.log10(max(bd, 0.5)) + random.gauss(0, 2))
            acc = abs(random.gauss(args.noise, 0.2))
            rows.append([sim_ts + timedelta(milliseconds=random.randint(0, 999)), v.vid, v.mac, v.floor,
                         round(nx, 2), round(ny, 2), round(acc, 2), bid, rssi])
        visitors[:] = [v for v in visitors if not v.done]
        return rows

    # 초기 인원: 몰 곳곳에 이미 쇼핑 중인 사람 배치 (도착 직후 상태로 생성 후 랜덤 시간 진행)
    if args.initial_visitors:
        spawn(args.initial_visitors)
        for v in visitors:
            for _ in range(random.randint(0, 600)):
                step(v, mall, args.hotspot, args.dwell_scale)
        visitors[:] = [v for v in visitors if not v.done]

    total = 0
    # ---- backfill: 과거 N분을 빠르게 생성 (30초치씩 모아서 적재)
    if args.backfill_minutes > 0:
        t = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=args.backfill_minutes)
        buf = []
        print(f"backfill {args.backfill_minutes} min ...")
        # 생성/적재하는 동안에도 시계는 흐르므로 "현재 시각"을 매번 다시 확인 → 실시간 구간과 공백 없이 이어짐
        while t < datetime.now(timezone.utc) - timedelta(seconds=1) and not stop["flag"]:
            buf.extend(tick(t))
            t += timedelta(seconds=1)
            if len(buf) >= 20000:
                if not args.dry_run:
                    sink.insert(buf)
                total += len(buf)
                buf = []
        if buf and not args.dry_run:
            sink.insert(buf)
        total += len(buf)
        print(f"backfill done: {total:,} rows, active visitors={len(visitors)}")

    # ---- realtime
    print(f"realtime start: arrival={args.arrival_per_min}/min, noise σ={args.noise}m, hosts={args.hosts}")
    started = time.time()
    next_t = float(int(time.time()))
    last_report, last_ctrl = 0.0, 0.0
    rows_since = 0
    while not stop["flag"]:
        now_wall = time.time()
        if now_wall - last_ctrl >= 5:
            load_control(args.control_file, args)
            last_ctrl = now_wall
        sim_ts = datetime.fromtimestamp(int(now_wall), tz=timezone.utc)
        rows = tick(sim_ts)
        if not args.dry_run:
            sink.insert(rows)
        total += len(rows)
        rows_since += len(rows)
        if now_wall - last_report >= 10:
            floors = [sum(1 for v in visitors if v.floor == f) for f in (1, 2, 3)]
            print(f"{datetime.now().strftime('%H:%M:%S')} active={len(visitors):4d} "
                  f"(1F {floors[0]:3d} / 2F {floors[1]:3d} / 3F {floors[2]:3d})  "
                  f"rows/s={rows_since / max(now_wall - last_report, 1):6.1f}  total={total:,}"
                  + (f"  hotspot={args.hotspot['zone_id']}" if args.hotspot else ""))
            last_report, rows_since = now_wall, 0
        if args.duration and now_wall - started >= args.duration:
            break
        next_t += 1.0
        sleep = next_t - time.time()
        if sleep > 0:
            time.sleep(sleep)
        else:
            next_t = time.time()
    print(f"stopped. total rows={total:,}")


if __name__ == "__main__":
    main()
