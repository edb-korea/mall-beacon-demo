# 3분 시연 시나리오

> 핵심 메시지: **"초당 수백 건씩 들어오는 실내 위치 데이터를 ClickHouse 가 적재와 동시에 집계하고, Superset 이 그 결과를 10초마다
> 도면 위에 그려 준다. 별도 스트리밍 엔진이나 배치 작업은 없다."**

---

## 시연 전 준비 (T-10분)

```bash
cd mall-beacon-demo

# 1) 데이터 초기화 + 시뮬레이터 시작 (최근 30분 백필 → 실시간)
python3 tools/ch_apply.py --truncate
python3 simulator/ctl.py clear
nohup python3 simulator/simulator.py --backfill-minutes 30 \
      --control-file simulator/control.json > sim.log 2>&1 &

# 2) 정상 동작 확인 (rows/s 가 400 이상, MV 최신 시각 = 원천 최신 시각)
python3 tools/status.py
```

브라우저 준비:

| 탭 | 내용 |
|---|---|
| 탭 1 | 대시보드 `http://10.0.8.192:8088/superset/dashboard/mall-beacon-live/` (auto-refresh 10초 확인) |
| 탭 2 | SQL Lab (DB `ClickHouse - Mall Beacon`, 아래 "보여줄 SQL" 미리 붙여 넣기) |
| 터미널 | `simulator/ctl.py` 명령을 칠 창 (글자 크게) |

체크리스트
- [ ] KPI "현재 체류 인원"이 400명 이상
- [ ] ★ 관제 맵에 3개 층 도면 + 동선이 보임 (배경지도 타일 로딩 확인)
- [ ] ⑨ 층별 추이에 30분 이상 데이터가 있음
- [ ] `simulator/control.json` 에 핫스팟 없음 (`python3 simulator/ctl.py status`)

---

## 대본

### 0:00 ~ 0:30 — 지금 몰 안의 상황 (KPI · ★ 실시간 관제 맵)

**화면**: 대시보드 맨 위 (KPI 4개 + 관제 맵)

> "120m × 60m 3층짜리 쇼핑몰입니다. 층마다 매장 10개와 복도·아트리움·에스컬레이터가 있고, 1층 아트리움이 정문입니다.
> 방문객 스마트폰이 BLE 비콘으로 1초마다 위치를 보냅니다. 지금 몰 안에 **약 450명**, 초당 450건이 들어오고 있습니다.
> 지도의 칸은 매장이고, 색이 진할수록 붐빕니다. 선은 각 방문객의 최근 3분 동선이고, 점은 지금 위치입니다.
> 이 화면은 10초마다 갱신됩니다."

포인트: 3개 층이 가로로 나란히 있음 / 가운데 띠가 복도 / 매장마다 선이 '나무'처럼 퍼진 것은 매장 안에서 둘러보는 동선.

### 0:30 ~ 1:10 — 공간 분석 (② 혼잡도 · ③ heatmap · ④ 위치 · ⑤ 동선)

**화면**: 스크롤해서 지도 4개

> "같은 데이터를 네 가지로 봅니다.
> **혼잡도**는 지금 구역별 인원, **heatmap**은 최근 10분 동안 사람들이 머문 곳입니다. 푸드코트, 베이커리, 카페가 뜨겁죠.
> **현재 위치**는 층별 색으로 450개 점을 찍은 것이고, **동선**을 보면 사람들이 복도의 두 줄기 레인으로 다니고,
> 층을 옮길 때는 서측·동측 에스컬레이터로 모입니다."

포인트: 측위 오차 0.8m 가 섞여 있지만 3초 평균으로 경로가 매끄럽다 / 매장 벽을 뚫고 다니는 선이 없다 (구역 판정이 정확함).

### 1:10 ~ 1:50 — 이벤트 발생: "2층 SPA 패션 타임세일" ⚡

**터미널**:

```bash
python3 simulator/ctl.py hotspot 2F-S03 8     # 2F SPA 패션 인기도 x8
```

> "지금 2층 SPA 매장에서 타임세일을 시작했다고 해 보겠습니다. 매장을 고를 때 이 매장을 고를 확률이 8배가 됩니다."

**화면**: 관제 맵 / ② 혼잡도 / ⑨ 층별 추이를 보면서 기다림

| 경과 | 화면 변화 (실측) |
|---|---|
| +30초 | 2층 동선이 SPA 패션(2층 위쪽 가운데)으로 몰리기 시작 |
| +1분 | ② 혼잡도에서 2F SPA 패션이 진한 색으로 바뀜 (평균 인원 약 20명 → 50명) |
| +2분 | ⑧ 시간대 heatmap 의 2F SPA 패션 줄 끝이 진해짐, 약 80명 |
| +3분 | 약 100명. ⑨ 추이에서 2F 비중이 커짐 |

> "별도 집계 작업 없이, 원천 데이터가 들어오는 순간 Materialized View 가 구역별·분 단위 집계를 갱신하기 때문에
> 1분 안에 대시보드에 나타납니다. 매장 운영팀은 이걸 보고 계산대 인력을 옮기거나 입장을 조절할 수 있습니다."

기다리는 동안 → 다음 단계로 넘어가고, 끝날 때 다시 지도로 돌아와 변화를 확인해도 좋습니다.

### 1:50 ~ 2:30 — 관계 분석 (⑥ Sankey · ⑦ 관계 그래프 · 연관도 표)

**화면**: 맨 아래 차트들

> "이번엔 '어디서 어디로 가는가'입니다.
> **Sankey**는 입구에서 들어와 1차, 2차, 3차에 어떤 카테고리 매장을 갔는지 보여줍니다. 첫 방문은 패션·뷰티·F&B가 많습니다.
> **관계 그래프**는 매장에서 매장으로 실제 이동한 경로이고, 선이 굵을수록 많이 이동한 겁니다.
> **연관도 표**의 lift 는 두 매장을 같이 방문하는 경향이 우연보다 몇 배 강한지를 나타냅니다.
> 예를 들어 **푸드코트와 시네마**처럼 lift 가 높은 조합은 묶음 쿠폰이나 동선 안내의 후보가 됩니다."

### 2:30 ~ 3:00 — 뒤에서 일어나는 일 (ClickHouse)

**터미널** 또는 **SQL Lab**:

```bash
python3 tools/status.py
```

> "ClickHouse 3노드에 샤드 3개, 샤드마다 레플리카 2개입니다. 같은 샤드의 두 레플리카 행 수가 같죠. 노드 한 대가 내려가도 데이터와 서비스는 그대로입니다.
> 원천 최신 시각과 집계 최신 시각이 같습니다. 집계 지연이 사실상 0초입니다.
> Superset 은 원천 수백만 행을 읽는 게 아니라 미리 집계된 결과를 읽기 때문에, 이 대시보드 전체가 1초 안에 그려집니다."

마무리:

```bash
python3 simulator/ctl.py clear    # 타임세일 종료
```

---

## 보여줄 SQL (SQL Lab)

```sql
-- 1) 초당 적재량 (최근 1분, 초 단위)
SELECT toStartOfSecond(ts) AS sec, count() AS rows
FROM mall.beacon_events
WHERE ts >= now() - INTERVAL 1 MINUTE
GROUP BY sec ORDER BY sec DESC LIMIT 10;

-- 2) 지금 가장 붐비는 매장
SELECT zone_label, visitors_now, density_per_100m2
FROM mall.v_zone_live
WHERE zone_type = 'store'
ORDER BY visitors_now DESC LIMIT 10;

-- 3) 한 방문객의 오늘 동선 (매장 방문 순서)
SELECT visitor_id, groupArray(zone_label) AS route, sum(dwell_s) AS dwell_s
FROM (SELECT * FROM mall.v_store_visits ORDER BY visitor_id, first_ts)
GROUP BY visitor_id
ORDER BY dwell_s DESC LIMIT 5;

-- 4) 동시방문 연관도 Top (lift)
SELECT * FROM mall.v_store_affinity WHERE co_visitors >= 10 ORDER BY lift DESC LIMIT 10;
```

---

## 질문이 나오면

| 질문 | 답변 포인트 |
|---|---|
| 실제 비콘 데이터는 어떻게 넣나? | 측위 엔진(삼변측량 / 핑거프린팅) 결과를 `mall.beacon_events` 에 INSERT 하면 됨. Kafka 엔진 테이블 → MV 로 바꿔도 아래 구조는 그대로 |
| 오차 0.8m 인데 구역 판정은 정확한가? | 매장 방문은 15초 이상 머문 경우만 인정 (문 앞 스침 제거). 동선은 3초 평균 |
| 규모가 커지면? | 샤딩 키가 visitor_id 라서 노드를 늘리면 적재·집계가 선형으로 분산됨. 집계 테이블은 원천보다 수백~수천 배 작음 |
| 개인정보는? | 기기 MAC 은 해시/익명 ID 로 바꿔 넣고, 대시보드는 집계만 보여줌. 원천 TTL 7일 |
| 왜 Superset 인가? | deck.gl 지도(Polygon / Heatmap / Scatter / Path / 멀티레이어)와 Sankey / Graph 를 코드 없이 한 대시보드에 구성 가능, ClickHouse 공식 드라이버 지원 |
