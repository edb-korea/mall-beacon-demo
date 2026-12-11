# 쇼핑몰 비콘 실시간 동선 분석 데모 (ClickHouse + Superset)

대형 쇼핑몰 안에서 BLE 비콘으로 측위한 방문객 위치를 **ClickHouse 3노드 클러스터**에 1초 단위로 적재하고,
**Apache Superset** 대시보드에서 다음을 실시간으로 보여주는 데모입니다.

- 건물 도면 위 **구역별 혼잡도** (3개 층을 한 화면에)
- 사람들의 이동을 **밀집도 heatmap**으로 표시
- **현재 방문객 위치**와 **실시간 동선(최근 3분 궤적)**
- **매장 간 흐름**(Sankey)과 **매장 관계 그래프**(Graph), **동시방문 연관도**(Lift)

![dashboard](docs/images/01_overview.png)

| 지도 차트 (혼잡도 · heatmap · 현재 위치 · 동선) | 분석 차트 (추이 · 시간대 heatmap · Sankey · 관계 그래프) |
|---|---|
| ![maps](docs/images/02_maps.png) | ![analytics](docs/images/03_analytics.png) |

> 위 스크린샷은 이 repo 의 스크립트만으로 만든 결과입니다. 시뮬레이터로 데이터를 적재하고, `provision_superset.py` 로
> Superset 6.1.0 에 자동 구성한 뒤 headless 브라우저로 캡처했습니다.

---

## 목차

1. [아키텍처](#1-아키텍처)
2. [repo 구성](#2-repo-구성)
3. [몰 레이아웃과 시뮬레이터](#3-몰-레이아웃과-시뮬레이터)
4. [ClickHouse 데이터 모델](#4-clickhouse-데이터-모델)
5. [구성 방법 (Quick Start)](#5-구성-방법-quick-start)
6. [Superset 구성](#6-superset-구성)
7. [시연 방법 (3분 시나리오)](#7-시연-방법-3분-시나리오)
8. [운영 · 트러블슈팅](#8-운영--트러블슈팅)
9. [정리(삭제)](#9-정리삭제)

---

## 1. 아키텍처

```mermaid
flowchart LR
    subgraph SIM["비콘 측위 시뮬레이터 (Python)"]
        V["방문객 에이전트 수백 명<br/>1초마다 위치 + 오차 0.8m"]
    end

    subgraph CH["ClickHouse 클러스터 'paul' (3 shard x 2 replica, 노드 3대 순환 배치)"]
        D["mall.beacon_events<br/>(Distributed, sharding key = visitor_id)"]
        subgraph SHARD["각 샤드 (ReplicatedMergeTree)"]
            L["beacon_events_local<br/>zone_id = Polygon Dictionary 로 적재 시 계산"]
            MV1["mv_visitor_state"] --> T1["visitor_state_local"]
            MV2["mv_zone_occupancy"] --> T2["zone_occupancy_1m_local"]
            MV3["mv_heat_grid"] --> T3["heat_grid_1m_local"]
            MV4["mv_store_visits"] --> T4["store_visits_local"]
            L --> MV1 & MV2 & MV3 & MV4
        end
        D --> L
        VW["Superset 용 VIEW (v_*)<br/>-Merge · 좌표 변환 · 구역명 JOIN"]
        T1 & T2 & T3 & T4 -.Distributed 조회.-> VW
    end

    subgraph SS["Apache Superset 6.x"]
        DS["데이터셋 = v_* VIEW"] --> C["deck.gl 지도 5종 + ECharts 5종<br/>대시보드 10초 자동 새로고침"]
    end

    V -- "HTTP INSERT (1초 배치)<br/>3개 노드 라운드로빈" --> D
    VW -- "clickhousedb:// (읽기 전용 계정)" --> DS
```

### 데이터 흐름

| 단계 | 내용 |
|---|---|
| ① 측위 | 시뮬레이터가 방문객마다 1초에 1건 `(ts, visitor_id, floor, x, y, beacon_id, rssi)` 생성 |
| ② 적재 | `mall.beacon_events`(Distributed)에 1초 배치 INSERT → `visitor_id` 해시로 3개 샤드에 분배 |
| ③ 구역 판정 | 샤드의 `beacon_events_local` 에 저장될 때 `zone_id` DEFAULT 식이 **Polygon Dictionary** 로 좌표→구역(45개)을 계산 |
| ④ 실시간 집계 | 같은 샤드에서 Materialized View 4개가 INSERT 블록마다 바로 집계 테이블에 반영 (네트워크 홉 없음) |
| ⑤ 복제 | 모든 `_local` 테이블은 Replicated* 엔진 → 같은 샤드의 다른 레플리카로 자동 복제 |
| ⑥ 조회 | Superset 은 `v_*` VIEW 만 조회. VIEW 가 Distributed 테이블로 3개 샤드를 병렬 조회하고 `-Merge` 로 합침 |
| ⑦ 표시 | 대시보드 10초 자동 새로고침, 실시간 데이터셋은 Superset 캐시를 끔(`cache_timeout = -1`) |

### 클러스터 토폴로지 (실측)

노드 3대에 ClickHouse 인스턴스가 2개씩(9000/9001) 떠 있고, 각 샤드의 레플리카 두 개는 서로 다른 노드에 놓입니다.

| 샤드 | replica 1 | replica 2 |
|---|---|---|
| 01 | whpg-sdw1 (10.0.3.219:9000) | whpg-sdw2 (10.0.14.73:9001) |
| 02 | whpg-sdw2 (10.0.14.73:9000) | whpg-sdw3 (10.0.6.109:9001) |
| 03 | whpg-sdw3 (10.0.6.109:9000) | whpg-sdw1 (10.0.3.219:9001) |

인스턴스마다 `{shard}`/`{replica}` 매크로가 다르므로 테이블은 표준 패턴
`ReplicatedMergeTree('/clickhouse/tables/{shard}/mall/<table>', '{replica}')` + `ON CLUSTER paul` 로 만듭니다.
노드 한 대가 내려가도 모든 샤드에 레플리카가 하나씩 남아 조회와 적재가 계속됩니다.

### 데모 환경

| 구성요소 | 주소 | 비고 |
|---|---|---|
| ClickHouse | 10.0.3.219 (sdw1), 10.0.14.73 (sdw2), 10.0.6.109 (sdw3) — HTTP 8123 | Altinity Antalya 26.6, 클러스터 `paul` |
| Superset | http://10.0.8.192:8088 | Superset 6.1.0 |
| 계정 | ClickHouse 관리자 `default`, Superset 조회용 `mall_ro`(이 데모가 생성), Superset 관리자 `admin` | 비밀번호는 `.env` 에만 둡니다 (git 제외) |

---

## 2. repo 구성

```
.
├── README.md                      ← 이 문서 (아키텍처 / 구성 / 시연)
├── .env.example                   ← 접속 정보 템플릿 (cp .env.example .env)
├── requirements.txt               ← clickhouse-connect, requests
├── sql/
│   ├── 01_database_functions.sql  ← DB, 좌표 변환 UDF (mall_lon / mall_lat / mall_gx / mall_kst)
│   ├── 02_zones.sql               ← 몰 레이아웃 45개 구역 VIEW + Polygon Dictionary
│   ├── 03_raw_events.sql          ← 원천 테이블 (ReplicatedMergeTree + Distributed)
│   ├── 04_materialized_views.sql  ← 집계 테이블 4종 + Materialized View 4종
│   ├── 05_superset_views.sql      ← Superset 데이터셋용 VIEW 14종
│   ├── 06_readonly_user.sql       ← Superset 전용 읽기 전용 계정
│   ├── 90_truncate_data.sql       ← 데이터만 초기화
│   └── 99_drop_all.sql            ← 전체 삭제
├── simulator/
│   ├── simulator.py               ← 비콘 측위 시뮬레이터
│   └── ctl.py                     ← 실행 중 유입량 / 핫스팟(타임세일) 변경
├── superset/
│   └── provision_superset.py      ← DB 연결 · 데이터셋 · 차트 · 대시보드 자동 생성 (멱등)
├── tools/
│   ├── ch_apply.py                ← sql/*.sql 적용 (.env 값 치환, ON CLUSTER)
│   ├── status.py                  ← 적재 속도 / 샤드 분포 / MV 지연 / 혼잡 Top5
│   └── common.py
└── docs/
    ├── superset_guide.md          ← Superset 수동 구성 가이드 (연결 → 데이터셋 → 차트 → 대시보드)
    ├── demo_scenario.md           ← 3분 시연 시나리오 (멘트 포함)
    └── images/
```

---

## 3. 몰 레이아웃과 시뮬레이터

### 3.1 레이아웃

한 층은 **120m × 60m**, 3개 층이 같은 평면입니다. 층마다 **매장 10개 + 공용 구역 5개(복도 2, 에스컬레이터 2, 아트리움 1)** 해서
15개 구역, 전체 **45개 구역**입니다. **1층 아트리움이 정문 출입구**입니다.

```
y=60 ┌────────┬────────┬────────┬────────┬────────┐
     │  S01   │  S02   │  S03   │  S04   │  S05   │   매장 (상단, 출입문 y=40)
y=40 ├────────┴──┬─────┼────────┼─────┬──┴────────┤
     │ CW 서측복도 │ EW  │   AT   │ EE  │ CE 동측복도 │   공용 통로 (보행 레인 y≈25~35)
     │  (0~36)   │에스컬│ 아트리움 │에스컬│ (84~120)  │   1F-AT = 정문 출입구
y=20 ├────────┬──┴─────┼────────┼─────┴──┬────────┤
     │  S06   │  S07   │  S08   │  S09   │  S10   │   매장 (하단, 출입문 y=20)
y=0  └────────┴────────┴────────┴────────┴────────┘
     x=0     24       48       72       96      120
```

| 층 | 매장 테마 (카테고리) |
|---|---|
| 1F | 뷰티 하우스, 코스메틱 랩, 주얼리 갤러리, 럭셔리 백, 슈즈 스튜디오, 카페 아트리움, 베이커리 1번가, 아이웨어 샵, 드럭스토어, 플라워&기프트 |
| 2F | 여성 캐주얼, 남성 클래식, SPA 패션, 데님 랩, 아웃도어, 스포츠 슈즈, 애슬레저, 언더웨어, 키즈 패션, 워치 부티크 |
| 3F | 일렉트로닉스, 북스&문구, 리빙&홈, 토이 킹덤, 푸드코트, 한식 다이닝, 디저트 카페, VR 게임존, 시네마, 펫 라운지 |

- 레이아웃의 원본은 SQL(`sql/02_zones.sql`의 `mall.zones` VIEW) 하나뿐입니다. 시뮬레이터도 시작할 때 이 VIEW 를 읽습니다.
- **지도 좌표**: Superset deck.gl 은 위경도만 다루므로 실내 좌표(m)를 UDF 로 바꿉니다.
  3개 층을 가로로 나란히(층 간격 15m) 배치하고, 기준점은 **잠실 앞 한강 수면 위 가상 좌표**로 정했습니다.
  OSM 배경지도가 물(단색)이라 도면과 heatmap 이 잘 보입니다.

### 3.2 시뮬레이터 모델 (`simulator/simulator.py`)

| 항목 | 동작 |
|---|---|
| 입장 | Poisson 도착 (기본 **분당 20명**), 1F 아트리움에서 등장 |
| 방문 매장 수 | 방문객마다 **3~7곳** (무작위) |
| 다음 매장 선택 | `인기도 × 카테고리 연관도 × 거리 감쇠 × 핫스팟 부스트` 가중 확률. 예) 푸드코트→시네마, 코스메틱→카페 연관이 높음 |
| 보행 | 0.9~1.4 m/s. 매장 출입문 → 복도 레인 → 목적 매장 출입문 순서로 이동 (벽 관통 없음) |
| 층간 이동 | 서측/동측 중 가까운 **에스컬레이터** 선택, 층당 12초 탑승 |
| 매장 체류 | 카테고리별 범위 (F&B 2.5~7분, 패션 1~4분 등), 매장 안에서 8~20초마다 둘러보기 |
| 퇴장 | 방문을 마치면 1F 아트리움으로 돌아가 퇴장 |
| 측위 | **1초마다**, 실제 위치에 **가우시안 오차 σ=0.8m** 를 섞어 적재. 최근접 비콘 ID 와 RSSI 도 함께 생성 (비콘 12m×10m 격자, 층당 60개) |
| 백필 | `--backfill-minutes N` : 최근 N분치를 빠르게 생성한 뒤 공백 없이 실시간 모드로 전환 → 대시보드가 처음부터 채워져 있음 |
| 실시간 제어 | `control.json` 을 5초마다 다시 읽음 → 실행 중 유입량 / 핫스팟 변경 (`simulator/ctl.py`) |

정상 상태에서 몰 안에는 약 **450명**이 있고, 적재량은 약 **450 rows/s** (하루 약 3,900만 행)입니다.
`--arrival-per-min`, `--max-visitors` 로 더 키울 수 있습니다.

---

## 4. ClickHouse 데이터 모델

### 4.1 객체 목록

| 구분 | 객체 | 엔진 / 설명 |
|---|---|---|
| UDF | `mall_lon(floor,x)`, `mall_lat(y)`, `mall_gx(floor,x)`, `mall_kst(t)` | 실내좌표 → 위경도 / 전역 x / KST 표시용 시각 |
| 마스터 | `mall.zones` | `VALUES` 기반 VIEW (45행). 모든 인스턴스에 동일하게 배포 |
| Dictionary | `mall.zone_dict` | `POLYGON` 레이아웃. `(전역x, y)` → `zone_id` (point-in-polygon) |
| 원천 | `mall.beacon_events_local` / `mall.beacon_events` | ReplicatedMergeTree (일 파티션, TTL 7일) / Distributed (`visitor_id`) |
| 집계 | `visitor_state_local` | ReplicatedAggregatingMergeTree: 방문객별 마지막 위치 (`argMax`), 첫/마지막 시각 |
| 집계 | `zone_occupancy_1m_local` | 분 × 구역: 체류 인원·초(`sum`), 순 방문자(`uniq`) |
| 집계 | `heat_grid_1m_local` | 분 × 층 × 2m 격자: 체류 인원·초 |
| 집계 | `store_visits_local` | 방문객 × 매장: 첫/마지막 시각, 체류 초 |
| MV | `mv_visitor_state`, `mv_zone_occupancy`, `mv_heat_grid`, `mv_store_visits` | 원천 `_local` → 집계 `_local` (같은 샤드) |
| 계정 | `mall_ro` | `readonly=2`, `SELECT, dictGet ON mall.*`, `CREATE TEMPORARY TABLE`(GLOBAL IN 용) |

### 4.2 Superset 용 VIEW

| VIEW | 차트 | 윈도우 | 핵심 로직 |
|---|---|---|---|
| `v_zones` | 건물 도면 | - | 구역 polygon JSON `[[lon,lat],...]` |
| `v_zone_live` | 도면 혼잡도 | 최근 15초 | 방문객별 마지막 구역(`argMaxMerge`) → 구역별 인원, 100㎡당 밀도 |
| `v_current_positions` | 현재 위치 | 최근 15초 | 방문객별 마지막 좌표 + 체류 시간 (`GLOBAL IN`) |
| `v_paths_live` | 실시간 동선 | 최근 3분 | 3초 평균(노이즈 완화) 좌표를 시간순 JSON 경로로 |
| `v_heat_10m` / `v_heat_1m` | 밀집도 heatmap | 최근 10분 / 분 단위 | 2m 격자 중심 위경도 + 가중치 |
| `v_zone_occupancy_1m` | 구역×시간 heatmap | 분 단위 | `sum(samples)/60` = 평균 체류 인원 (진행 중인 분은 경과 초로 나눔) |
| `v_floor_occupancy_1m` | 층별 추이 | 분 단위 | 위와 같은 방식, 층 단위 |
| `v_kpi_live` | KPI 4종 | 오늘 / 현재 | 현재 인원, 오늘 방문객, 평균 체류(분), 1인당 방문 매장 |
| `v_store_visits` | (상세) | - | 15초 이상 머문 경우만 "방문"으로 인정 (문 앞 노이즈 제거) |
| `v_store_flow_pairs` | 매장 관계 그래프 | 최근 60분 | 방문 순서에서 연속된 두 매장 → 방향 있는 edge |
| `v_category_flow_steps` | 매장 간 흐름 (Sankey) | 최근 60분 | 입구 → 1~4차 방문 카테고리 (단계를 노드명에 붙여 순환 방지) |
| `v_store_flow_steps` | (매장 단위 Sankey) | 최근 60분 | 위와 같은 방식, 매장 단위 |
| `v_store_affinity` | 동시방문 연관도 | 오늘 | support / confidence / **lift** |

### 4.3 설계 포인트

- **샤딩 키 = visitor_id**: 한 방문객의 데이터가 항상 같은 샤드에 모입니다. 방문객 단위 집계(마지막 위치, 매장 방문 순서)가 샤드 안에서 끝나고,
  MV 가 Distributed 를 거치지 않고 같은 샤드의 `_local` 에 바로 씁니다.
- **가산 지표 설계**: `samples`(1초 측위 건수) = 체류 인원·초 입니다. `samples / 60` 은 그 분의 평균 인원이고, 구역·층끼리 더해도 정확합니다.
  `uniq` 순 방문자는 상태(`uniqState`)로 저장해서 샤드 간 병합해도 정확합니다.
- **WHERE 를 먼저 걸어도 정확한 argMax**: `last_ts` 가 `SimpleAggregateFunction(max)` 이므로 `WHERE last_ts >= now()-15s` 로 먼저 줄여도
  최신 행이 남아 `argMaxMerge` 결과가 정확합니다.
- **구역 판정은 적재 시점에 Polygon Dictionary 로**: 오차 때문에 건물 밖에 찍힌 점은 경계 안으로 보정한 뒤 판정합니다.
  > ⚠️ 이 버전(26.6 Antalya)에서 단순 Polygon(`Array(Tuple)`) 키나 `STORE_POLYGON_KEY_COLUMN` 옵션을 쓰면 조회 결과가 비거나 틀렸습니다.
  > **MultiPolygon 키 + `LAYOUT(POLYGON())`** 조합으로 45개 구역을 6개 인스턴스 모두에서 전수 검증했습니다.
- **정적 마스터는 VALUES VIEW 로**: 이 클러스터는 `{replica}` 매크로가 노드 단위라 "모든 인스턴스가 한 레플리카 그룹"인 테이블을 만들 수 없습니다.
  45행짜리 마스터는 VIEW 로 `ON CLUSTER` 배포해서 복제할 필요를 없앴습니다.
- **KST 표시**: Superset 은 시간 값을 UTC 로 표시합니다. 차트 X축에는 `time_kst`(KST 벽시계를 UTC 로 재해석한 값)를 쓰고,
  기간 필터는 실제 시각 컬럼 `minute` 에 SQL(`minute >= now() - INTERVAL 60 MINUTE`)로 겁니다.

---

## 5. 구성 방법 (Quick Start)

### 5.0 사전 조건

- Python 3.9+ (`pip install -r requirements.txt`)
- ClickHouse HTTP(8123) 접근 가능, `default` 계정으로 `ON CLUSTER` DDL 실행 가능
- Superset 서버에 ClickHouse 드라이버 설치: `pip install clickhouse-connect` (Superset 의 python 환경에서)
- Superset 을 보는 브라우저가 인터넷에 접근 가능해야 함 (OSM 배경지도 타일)

### 5.1 접속 정보

```bash
git clone <this repo> && cd mall-beacon-demo
pip install -r requirements.txt
cp .env.example .env      # 비밀번호 채우기 (CH_PASSWORD, RO_PASSWORD, SUPERSET_PASSWORD)
```

### 5.2 ClickHouse 스키마 생성

```bash
python3 tools/ch_apply.py            # sql/01 ~ 06 을 순서대로 적용 (ON CLUSTER)
```

```
connected: 10.0.3.219 / ClickHouse 26.6.8.20004.altinityantalya
=== sql/01_database_functions.sql
  OK   CREATE DATABASE IF NOT EXISTS mall ...
  ...
=== sql/06_readonly_user.sql
  OK   GRANT ON CLUSTER paul CREATE TEMPORARY ...
done.
```

여러 번 실행해도 됩니다 (`IF NOT EXISTS` / `CREATE OR REPLACE`). `--dry-run` 으로 치환된 SQL 만 볼 수 있습니다.

### 5.3 시뮬레이터 실행

```bash
# 최근 30분치를 백필한 뒤 실시간 진행 (백그라운드)
nohup python3 simulator/simulator.py --backfill-minutes 30 \
      --control-file simulator/control.json > sim.log 2>&1 &

tail -f sim.log
# realtime start: arrival=20.0/min, noise σ=0.8m, hosts=10.0.3.219,10.0.14.73,10.0.6.109
# 14:08:41 active= 451 (1F 152 / 2F 138 / 3F 161)  rows/s= 451.0  total=819,077
```

주요 옵션:

| 옵션 | 기본값 | 설명 |
|---|---|---|
| `--arrival-per-min` | 20 | 분당 평균 입장 인원 |
| `--max-visitors` | 500 | 동시 체류 상한 |
| `--min-stores` / `--max-stores` | 3 / 7 | 방문 매장 수 범위 |
| `--noise` | 0.8 | 측위 오차 σ (m) |
| `--dwell-scale` | 1.0 | 매장 체류 시간 배수 (시연을 빠르게 하려면 0.5) |
| `--backfill-minutes` | 0 | 시작 전에 최근 N분 데이터 생성 |
| `--initial-visitors` | 0 | 시작 시 몰 안에 미리 배치할 인원 |
| `--hotspot` | - | 특정 매장 인기도 ×5 (예: `2F-S03`) |
| `--control-file` | - | 실행 중 제어 파일 (`simulator/ctl.py` 로 수정) |
| `--dry-run` | - | 적재 없이 시뮬레이션만 |

### 5.4 상태 확인

```bash
python3 tools/status.py
```

```
최근 10초 적재 (rows/s)                   464.1
전체 이벤트 / 방문객                         962.77 thousand rows / 986 visitors
원천 최신 시각 vs MV(visitor_state) 최신 시각  2026-12-11 14:14:01.999  vs  2026-12-11 14:14:01.999
KPI 현재/오늘/평균체류(분)/1인당매장              465 / 986 / 20.0 / 3.88

[샤드·레플리카별 원천 행 수]  (같은 샤드의 두 레플리카는 값이 같아야 정상)
  shard 01  whpg-sdw1:9000  324,578
  shard 01  whpg-sdw2:9001  324,578
  ...
[지금 가장 붐비는 구역 Top 5]
  3F 푸드코트                31명  (6.46명/100㎡)
  1F 베이커리 1번가            28명  (5.83명/100㎡)
```

---

## 6. Superset 구성

### 6.1 자동 구성 (권장)

```bash
python3 superset/provision_superset.py
# Superset: http://10.0.8.192:8088
#   [db] 연결 테스트 OK: clickhousedb://mall_ro:***@10.0.3.219:8123/mall
#   [dataset] v_zones ... (14개)
#   [chart] created ... (16개)
#   [dashboard] layout updated
# 완료 → http://10.0.8.192:8088/superset/dashboard/mall-beacon-live/
```

- 이름 기준으로 이미 있으면 수정하고 없으면 만듭니다. 몇 번을 실행해도 중복이 생기지 않습니다.
- 배경지도를 바꾸려면 `--map-style 'tile://https://...'` 또는 `mapbox://styles/...` (Mapbox 키 필요) 를 넘기면 됩니다.

만들어지는 것:

| # | 차트 | 유형 (viz_type) | 데이터셋 |
|---|---|---|---|
| KPI | 현재 체류 인원 / 오늘 누적 방문객 / 평균 체류시간 / 1인당 방문 매장 | Big Number (`big_number_total`) | `v_kpi_live` |
| ① | 건물 도면 (3개 층) | deck.gl Polygon | `v_zones` |
| ② | **도면 혼잡도** (구역별 현재 인원) | deck.gl Polygon | `v_zone_live` |
| ③ | **밀집도 heatmap** (최근 10분) | deck.gl Heatmap | `v_heat_10m` |
| ④ | **현재 방문객 위치** (층별 색상) | deck.gl Scatter | `v_current_positions` |
| ⑤ | **실시간 동선** (최근 3분 궤적) | deck.gl Path | `v_paths_live` |
| ⑥ | **매장 간 흐름** (입구→1~4차 방문 카테고리) | Sankey (`sankey_v2`) | `v_category_flow_steps` |
| ⑦ | **매장 관계 그래프** (매장→매장 이동) | Graph (`graph_chart`) | `v_store_flow_pairs` |
| ⑧ | 매장별 시간대 밀집도 | Heatmap (`heatmap_v2`) | `v_zone_occupancy_1m` |
| ⑨ | 층별 체류 인원 추이 | Area (`echarts_area`) | `v_floor_occupancy_1m` |
| ★ | **실시간 관제 맵** = ① + ② + ⑤ + ④ 겹쳐 보기 | deck.gl Multiple Layers | - |
| + | 매장 동시방문 연관도 (Lift) | Table | `v_store_affinity` |

대시보드는 **10초마다 자동 새로고침**하고, 실시간 데이터셋은 캐시를 끕니다.

### 6.2 수동 구성

DB 연결, 데이터셋 등록, 차트별 설정값, 대시보드 배치를 하나씩 따라 하는 방법은 **[docs/superset_guide.md](docs/superset_guide.md)** 에 있습니다.

---

## 7. 시연 방법 (3분 시나리오)

멘트를 포함한 전체 대본은 **[docs/demo_scenario.md](docs/demo_scenario.md)** 에 있습니다. 요약:

| 시간 | 화면 | 포인트 |
|---|---|---|
| 0:00~0:30 | KPI + ★ 실시간 관제 맵 | 3개 층 도면 위에서 450명이 1초 단위로 움직임. 10초마다 갱신 |
| 0:30~1:10 | ② 혼잡도 · ③ heatmap · ④ 위치 · ⑤ 동선 | 어디가 붐비는지, 사람들이 어떤 길로 다니는지 (복도 레인, 에스컬레이터) |
| 1:10~1:50 | **이벤트**: `ctl.py hotspot 2F-S03 8` (2F SPA 패션 타임세일) | 1~2분 안에 2F 혼잡도·heatmap·⑨ 추이가 바뀌는 것을 확인 |
| 1:50~2:30 | ⑥ Sankey · ⑦ 관계 그래프 · 연관도 표 | "푸드코트 → 시네마" 같은 동선 패턴 → 매장 배치 / 교차 프로모션 |
| 2:30~3:00 | `tools/status.py` 또는 SQL Lab | 초당 450건 적재, MV 지연 0초, 샤드 3 × 레플리카 2 분산·복제 |

```bash
# 시연 전 준비 (깨끗한 상태에서 30분 백필)
python3 tools/ch_apply.py --truncate
python3 simulator/ctl.py clear
nohup python3 simulator/simulator.py --backfill-minutes 30 --control-file simulator/control.json > sim.log 2>&1 &

# 시연 중 이벤트
python3 simulator/ctl.py hotspot 2F-S03 8     # 2F SPA 패션 타임세일
python3 simulator/ctl.py rate 40              # 주말 오후 유입 증가
python3 simulator/ctl.py clear                # 원상 복구
```

---

## 8. 운영 · 트러블슈팅

| 증상 | 원인 / 조치 |
|---|---|
| `provision_superset.py` 가 `로그인 실패 (401)` | Superset 계정/비밀번호 확인 (`.env` 의 `SUPERSET_USER/PASSWORD`). LDAP/OAuth 인증이면 DB 계정을 따로 만들어야 함 |
| DB 연결 테스트 실패 | Superset python 환경에 `clickhouse-connect` 설치 후 재시작. Superset 서버 → ClickHouse 8123 방화벽 확인 |
| 지도 배경이 회색이고 도형만 보임 | 브라우저가 OSM 타일(tile.openstreetmap.org)에 접근하지 못함. 도형은 정상이라 시연에는 지장 없음 |
| Carto 배경에 "API KEY REQUIRED" 워터마크 | Superset 기본 목록의 "Dark (OSM)"(Carto)는 현재 키가 필요함. 기본값인 OSM Streets 를 쓰거나 Mapbox 키 설정 |
| 차트 시간이 9시간 어긋남 | X축을 `minute` 대신 `time_kst` 로. 기간 필터는 `minute` 에 SQL 로 |
| Sankey 가 "loop" 오류 | 노드명에 단계가 없으면 A→B→A 순환이 생김. `v_category_flow_steps` / `v_store_flow_steps` 사용 |
| Polygon Dictionary 결과가 빔 | 4.3 참고 — MultiPolygon 키 + `LAYOUT(POLYGON())` 사용, `CREATE OR REPLACE DICTIONARY` 로 다시 생성 |
| `ON CLUSTER` DDL 타임아웃 | 한 인스턴스가 내려가 있으면 분산 DDL 이 기다림. `system.distributed_ddl_queue` 확인 |
| 데이터 초기화 | `python3 tools/ch_apply.py --truncate` (스키마 유지) |

**리소스 참고**: 450 rows/s 기준 원천 데이터는 하루 약 3,900만 행이고, 압축 후 수백 MB 수준입니다. 원천 TTL 7일, 분 단위 집계 TTL 30일입니다.

---

## 9. 정리(삭제)

```bash
kill $(pgrep -f "simulator/simulator.py")     # 시뮬레이터 중지
python3 tools/ch_apply.py --drop               # mall DB, UDF, mall_ro 계정 삭제 (ON CLUSTER)
```

Superset 쪽은 대시보드 `mall-beacon-live`, `KPI ·`/`①~⑨`/`★` 로 시작하는 차트, 데이터베이스 `ClickHouse - Mall Beacon` 을 지우면 됩니다.
