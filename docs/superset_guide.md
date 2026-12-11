# Superset 구성 가이드 (수동)

`superset/provision_superset.py` 가 아래 내용을 모두 자동으로 해 줍니다. 이 문서는 **직접 만들어 보거나**, 자동 구성된 차트를
**수정할 때** 참고용입니다. 기준 버전은 Superset **6.1.0** 입니다 (5.x 도 거의 같음).

목차
1. [ClickHouse 연결](#1-clickhouse-연결)
2. [데이터셋 등록](#2-데이터셋-등록)
3. [차트 만들기 (9종 + 오버레이)](#3-차트-만들기)
4. [대시보드 구성](#4-대시보드-구성)
5. [실시간 갱신 설정](#5-실시간-갱신-설정)
6. [자주 막히는 부분](#6-자주-막히는-부분)

---

## 1. ClickHouse 연결

### 1.1 드라이버

Superset 의 python 환경에 `clickhouse-connect` 가 있어야 합니다.

```bash
# 컨테이너 예시 (Superset 6.x 공식 이미지는 uv 가상환경 사용)
docker exec -u root superset uv pip install --python /app/.venv/bin/python clickhouse-connect
docker restart superset
# pip 환경이면: pip install clickhouse-connect
```

### 1.2 Database 추가

**Settings ▸ Database Connections ▸ + Database** → **ClickHouse Connect (Superset)** 선택 →
"Connect this database with a SQLAlchemy URI string instead" 를 눌러 URI 를 입력합니다.

```
clickhousedb://mall_ro:<RO_PASSWORD>@10.0.3.219:8123/mall
```

| 항목 | 값 |
|---|---|
| Display Name | `ClickHouse - Mall Beacon` |
| 사용자 | `mall_ro` (sql/06 에서 만든 읽기 전용 계정. 비밀번호에 `#` 같은 특수문자가 있으면 URL 인코딩 → `%23`) |
| Host | Superset 서버에서 접근 가능한 ClickHouse 노드 (3대 중 아무거나. 모두 같은 결과) |
| Advanced ▸ SQL Lab | Expose database in SQL Lab ✔ (시연 중 SQL 보여줄 때 유용) |
| Advanced ▸ Performance | Chart cache timeout 비워 둠 (데이터셋에서 개별 설정) |

**Test Connection** → "Connection looks good!" 이 나오면 **Connect**.

---

## 2. 데이터셋 등록

**Datasets ▸ + Dataset** → Database `ClickHouse - Mall Beacon` → Schema `mall` → 아래 VIEW 를 하나씩 추가합니다.

| 데이터셋 | 용도 | Cache timeout | 시간 컬럼 (Is temporal / Default datetime) |
|---|---|---|---|
| `v_zones` | 건물 도면 | 3600 | - |
| `v_zone_live` | 도면 혼잡도 | **-1** | - |
| `v_current_positions` | 현재 위치 | **-1** | `last_ts` |
| `v_paths_live` | 실시간 동선 | **-1** | `last_ts` |
| `v_heat_10m` | 밀집도 heatmap | **-1** | - |
| `v_kpi_live` | KPI | **-1** | - |
| `v_zone_occupancy_1m` | 구역 × 시간 heatmap | **-1** | `time_kst` |
| `v_floor_occupancy_1m` | 층별 추이 | **-1** | `time_kst` |
| `v_category_flow_steps` | Sankey | **-1** | - |
| `v_store_flow_pairs` | 관계 그래프 | **-1** | - |
| `v_store_affinity` | 연관도 표 | **-1** | - |
| (선택) `v_heat_1m`, `v_store_visits`, `v_store_flow_steps` | 분석 / 드릴다운 | -1 | `time_kst` / `first_ts` |

- **Cache timeout `-1`** = Superset 결과 캐시를 쓰지 않음 (데이터셋 ▸ Edit ▸ Settings ▸ Cache timeout).
  실시간 데이터셋에 캐시가 걸리면 자동 새로고침을 해도 같은 값이 보입니다.
- `time_kst` 는 KST 벽시계 시각을 UTC 로 재해석한 **표시용** 컬럼입니다 (Superset 은 시간을 UTC 로 표시하기 때문).
  기간 필터는 실제 시각 컬럼 `minute` 에 **Custom SQL** 로 겁니다 → `minute >= now() - INTERVAL 60 MINUTE`

---

## 3. 차트 만들기

공통: **Charts ▸ + Chart** → 데이터셋 선택 → 차트 유형 선택.

### 지도 차트 공통 설정 (deck.gl)

| 항목 | 값 |
|---|---|
| Map Style | `Streets (OSM)` (= `https://tile.openstreetmap.org/{z}/{x}/{y}.png`) |
| Viewport | longitude `127.08201`, latitude `37.52357`, zoom `16.7` (반폭) / `17.75` (전체폭) |
| Auto Zoom | 끔 (새로고침할 때마다 화면이 움직이지 않게) |

> 몰 좌표는 잠실 앞 **한강 수면 위 가상 좌표**입니다. 배경이 물(단색)이라 도면이 깔끔하게 보입니다.
> "Dark (OSM)"(Carto) 스타일은 현재 API 키가 필요해서 워터마크가 나옵니다.

---

### KPI · Big Number ×4 — `v_kpi_live`

| 차트 이름 | Metric (Custom SQL) | Number format |
|---|---|---|
| KPI · 현재 체류 인원 | `MAX(visitors_now)` | `,d` |
| KPI · 오늘 누적 방문객 | `MAX(visitors_today)` | `,d` |
| KPI · 평균 체류시간(분) | `MAX(avg_stay_min)` | `.1f` |
| KPI · 1인당 방문 매장 수 | `MAX(stores_per_visitor)` | `.2f` |

차트 유형: **Big Number**. VIEW 가 1행이라 MAX/SUM 어느 것이든 같습니다.

---

### ① 건물 도면 — deck.gl Polygon — `v_zones`

| 항목 | 값 |
|---|---|
| Polygon Column | `polygon_json` |
| Polygon Encoding | `JSON` |
| Metric | `MAX(type_rank)` (매장 3 / 아트리움 2 / 에스컬레이터 1 / 복도 0 → 구역 유형별 색) |
| Elevation | Fixed `0` |
| Color Scheme Type | Linear palette → `blue_white_yellow` |
| Opacity | 35 · Filled ✔ · Stroked ✔ · Line width 1 |
| Legend Position | None |

★ 오버레이의 바닥 레이어로 씁니다.

### ② 도면 혼잡도 — deck.gl Polygon — `v_zone_live`

| 항목 | 값 |
|---|---|
| Polygon Column / Encoding | `polygon_json` / `JSON` |
| Metric | `SUM(visitors_now)` (밀도로 보려면 `SUM(density_per_100m2)`) |
| Elevation | Fixed `0` (3D 로 보여주려면 Metric 으로 바꾸고 Extruded ✔) |
| Color Scheme Type | Linear palette → `schemeYlOrRd` |
| Number of buckets | 5 · Legend Position: Top right |
| Opacity | 80 · Filled ✔ · Stroked ✔ |
| Extra data for JS | `zone_label`, `density_per_100m2` (툴팁용) |

### ③ 밀집도 Heatmap — deck.gl Heatmap — `v_heat_10m`

| 항목 | 값 |
|---|---|
| Longitude & Latitude | `lon` / `lat` |
| Size (Weight) | `SUM(weight)` |
| Intensity | 1 |
| Intensity Radius | 25 |
| Aggregation | `sum` (소문자. 대문자로 넣으면 Explore 화면에서 오류) |
| Color Scheme Type | Linear palette → `fire` |
| Row limit | 10000 |

### ④ 현재 방문객 위치 — deck.gl Scatterplot — `v_current_positions`

| 항목 | 값 |
|---|---|
| Longitude & Latitude | `lon` / `lat` |
| Point Size | Fixed `0.8` · Point Unit: `Radius in meters` |
| Min / Max radius (px) | 2 / 8 |
| Color Scheme Type | Categorical palette · Dimension `floor_name` (층별 색) |
| Extra data for JS | `visitor_label`, `zone_name`, `stay_seconds` |
| Row limit | 5000 |

### ⑤ 실시간 동선 — deck.gl Path — `v_paths_live`

| 항목 | 값 |
|---|---|
| Lines column | `path_json` |
| Lines encoding | `JSON` |
| Line width | 2 (pixels) |
| Color | 민트색, 투명도 0.55 (겹치는 동선이 진하게 보이도록) |
| Extra data for JS | `visitor_label`, `current_floor_name` |
| Row limit | 300 |

> 경로는 3초 평균 좌표라 측위 노이즈가 줄어 보입니다. 층을 옮기면 에스컬레이터 지점에서 옆 층 도면으로 선이 이어집니다.

### ★ 실시간 관제 맵 — deck.gl Multiple Layers

| 항목 | 값 |
|---|---|
| deck.gl layers (charts) | ① 건물 도면 → ② 도면 혼잡도 → ⑤ 실시간 동선 → ④ 현재 위치 (먼저 고른 것이 아래) |
| Viewport | zoom `17.75` (대시보드 전체폭) |

> Multiple Layers 는 각 차트를 **백엔드**(viz.py)로 다시 조회합니다. Polygon 차트에 **Elevation(point_radius_fixed)** 값이 없으면
> `KeyError: 'point_radius_fixed'` 가 납니다 → Polygon 차트에서 Elevation 을 Fixed 0 으로 꼭 저장하세요.

---

### ⑥ 매장 간 흐름 — Sankey — `v_category_flow_steps`

| 항목 | 값 |
|---|---|
| Source | `source` |
| Target | `target` |
| Metric | `SUM(visitors)` |
| Row limit | 1000 |

노드가 `입구 → 1차 패션 → 2차 F&B → …` 처럼 단계별로 나뉘어 있어 순환이 생기지 않습니다.
매장 단위로 보려면 `v_store_flow_steps` 를 쓰고 Row limit 을 60~100 으로 줄이세요 (노드가 많아집니다).

### ⑦ 매장 관계 그래프 — Graph Chart — `v_store_flow_pairs`

| 항목 | 값 |
|---|---|
| Source / Target | `source` / `target` |
| Metric | `SUM(moves)` (edge 두께) |
| Source category / Target category | `source_floor` / `target_floor` (층별 노드 색) |
| Layout | Force · Edge symbols: `none,arrow` (방향 표시) |
| Enable node dragging / Enable graph roaming | ✔ / ✔ |
| Row limit | 120 |

### ⑧ 매장별 시간대 밀집도 — Heatmap — `v_zone_occupancy_1m`

| 항목 | 값 |
|---|---|
| X Axis | `time_kst` · Time grain `Minute` |
| Y Axis (Group by) | `zone_label` |
| Metric | `SUM(avg_occupancy)` |
| Filters | `zone_type = store` + Custom SQL `minute >= now() - INTERVAL 60 MINUTE` |
| Time range | No filter |
| Linear color scheme | `schemeYlOrRd` · Normalize across: heatmap |
| X Axis format | `%H:%M` |

### ⑨ 층별 체류 인원 추이 — Area Chart — `v_floor_occupancy_1m`

| 항목 | 값 |
|---|---|
| X-axis | `time_kst` · Time grain `Minute` |
| Metrics | `SUM(avg_occupancy)` |
| Dimensions | `floor_name` |
| Filters | Custom SQL `minute >= now() - INTERVAL 60 MINUTE` |
| Time range | No filter |
| Stacked Style | Stack · Opacity 0.6 · Marker 끔 |

### (추가) 매장 동시방문 연관도 — Table — `v_store_affinity`

| 항목 | 값 |
|---|---|
| Query mode | Raw records |
| Columns | `store_a, store_b, co_visitors, support, confidence_a_to_b, lift` |
| Filters | Custom SQL `co_visitors >= 5` |
| Ordering | `lift` 내림차순 · Row limit 30 · Show cell bars ✔ |

`lift > 1` 이면 두 매장을 함께 방문하는 경향이 우연보다 강하다는 뜻입니다 (교차 프로모션 후보).

---

## 4. 대시보드 구성

**Dashboards ▸ + Dashboard** → 제목 `쇼핑몰 비콘 실시간 동선 분석` → Edit 에서 차트를 끌어다 배치합니다.
(그리드 한 줄 = 12칸)

```
┌──────────────┬──────────────┬──────────────┬──────────────┐
│ KPI 현재 인원  │ KPI 오늘 방문  │ KPI 평균 체류  │ KPI 1인당 매장 │  각 3칸, 높이 22
├──────────────┴──────────────┴──────────────┴──────────────┤
│          ★ 실시간 관제 맵 (도면 + 혼잡도 + 동선 + 현재 위치)          │  12칸, 높이 75
├─────────────────────────────┬─────────────────────────────┤
│ ② 도면 혼잡도                  │ ③ 밀집도 Heatmap               │  6칸씩, 높이 55
├─────────────────────────────┼─────────────────────────────┤
│ ④ 현재 방문객 위치              │ ⑤ 실시간 동선                  │  6칸씩, 높이 55
├───────────────────────┬─────┴─────────────────────────────┤
│ ⑨ 층별 체류 인원 추이     │ ⑧ 매장별 시간대 밀집도                 │  5칸 + 7칸, 높이 70
├───────────────────────┴─────┬─────────────────────────────┤
│ ⑥ 매장 간 흐름 (Sankey)        │ ⑦ 매장 관계 그래프              │  6칸씩, 높이 90
├─────────────────────────────┼─────────────────────────────┤
│ 매장 동시방문 연관도 (Table)     │ ① 건물 도면                    │  6칸씩, 높이 60
└─────────────────────────────┴─────────────────────────────┘
```

이야기 순서: **지금 상황(KPI · 관제 맵) → 공간 분석(혼잡 · 밀집 · 위치 · 동선) → 시간 분석(추이 · 시간대) → 관계 분석(흐름 · 그래프 · 연관도)**.

---

## 5. 실시간 갱신 설정

| 위치 | 설정 |
|---|---|
| 대시보드 | 우측 상단 `···` ▸ **Set auto-refresh interval ▸ 10 seconds** → Save. 저장해 두려면 Edit properties ▸ Advanced(JSON) 에 `"refresh_frequency": 10` |
| 데이터셋 | 실시간 데이터셋 Cache timeout `-1` (2장 표 참고) |
| VIEW | `now()` 기준 고정 윈도우(15초 / 3분 / 10분 / 60분) → 시간 필터 없이 새로고침만 하면 최신 상태 |

> 10초보다 짧게 하면 deck.gl 차트가 다시 그려지는 동안 깜빡임이 잦아집니다. 시연에는 10초가 적당합니다.

---

## 6. 자주 막히는 부분

| 증상 | 해결 |
|---|---|
| Test Connection 실패 | `clickhouse-connect` 미설치 / Superset → ClickHouse 8123 방화벽 / 비밀번호 특수문자 URL 인코딩 |
| deck.gl 차트에 도형만 있고 배경 없음 | 브라우저가 OSM 타일에 접근 못 함 (오프라인 망). 도형은 정상 |
| 배경에 "API KEY REQUIRED" | Carto "Dark (OSM)" 스타일 → `Streets (OSM)` 로 변경 |
| Multiple Layers 에서 `'point_radius_fixed'` | Polygon 차트에 Elevation Fixed 0 저장 (3장 ★ 참고) |
| Heatmap(deck.gl) `Cannot read properties of null (reading 'toUpperCase')` | Aggregation 값을 `sum` (소문자) 으로 다시 선택 |
| 시간축이 9시간 이전으로 보임 | X축을 `time_kst` 로 (Superset 은 UTC 로 표시함) |
| Sankey "There is a loop" | 단계 없는 source/target 사용 → `v_category_flow_steps` 사용 |
| 숫자가 안 바뀜 | 데이터셋 Cache timeout `-1`, 대시보드 auto-refresh 확인, 시뮬레이터 실행 여부 (`tools/status.py`) |
| SQL Lab 에서 `Not enough privileges` | `mall_ro` 는 `mall.*` SELECT + dictGet + CREATE TEMPORARY TABLE 만 있음 (의도된 권한) |
