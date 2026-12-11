-- =====================================================================
-- 05. Superset 조회용 VIEW (Superset 은 v_* 만 데이터셋으로 등록)
-- ---------------------------------------------------------------------
--  * -Merge 함수, 좌표 변환(mall_lon/mall_lat), 구역명 JOIN 을 VIEW 안에 숨겨서
--    Superset 에서는 "컬럼만 고르면" 차트가 되도록 만든다.
--  * "실시간" 계열 VIEW 는 now() 기준 고정 윈도우를 사용 → Superset 시간 필터 없이 자동 새로고침만으로 갱신
--  * time_kst 컬럼 = 차트 X축 표시용 (KST 벽시계). 기간 필터는 minute 컬럼에 SQL 로 건다
--      예) Custom SQL WHERE:  minute >= now() - INTERVAL 60 MINUTE
--
--   VIEW                    차트                          윈도우
--   v_zones                 건물 도면 (Polygon)            -
--   v_zone_live             도면 혼잡도 (Polygon)           최근 15초 위치
--   v_current_positions     현재 위치 (Scatter)            최근 15초
--   v_paths_live            실시간 동선 (Path)             최근 3분 궤적
--   v_heat_10m              밀집도 heatmap (deck.gl)       최근 10분
--   v_heat_1m               밀집도 (시간필터 가능)          분 단위
--   v_zone_occupancy_1m     구역 x 시간 heatmap            분 단위
--   v_floor_occupancy_1m    층별 체류 인원 추이             분 단위
--   v_kpi_live              KPI (Big Number)              오늘/현재
--   v_store_visits          매장 방문 상세                  -
--   v_store_flow_pairs      매장 관계 그래프 (Graph)        최근 60분
--   v_store_flow_steps      매장 간 흐름 - 매장 단위        최근 60분
--   v_category_flow_steps   매장 간 흐름 (Sankey) - 카테고리 최근 60분
--   v_store_affinity        매장 동시방문 연관도 (Table)    오늘
-- =====================================================================

-- 건물 도면: 45개 구역 polygon (Superset deck.gl Polygon 의 Polygon Column = polygon_json, type = JSON)
CREATE OR REPLACE VIEW mall.v_zones ON CLUSTER ${CH_CLUSTER} AS
SELECT
    zone_id, floor, floor_name, zone_name, zone_label, zone_type, category,
    area_m2, popularity, center_lon, center_lat, polygon_json,
    multiIf(zone_type = 'store', 3, zone_type = 'atrium', 2, zone_type = 'escalator', 1, 0) AS type_rank
FROM mall.zones;

-- 도면 혼잡도: 구역별 "지금" 인원 (방문객의 마지막 측위가 15초 이내인 경우만 현재 인원으로 간주)
CREATE OR REPLACE VIEW mall.v_zone_live ON CLUSTER ${CH_CLUSTER} AS
WITH cur AS
(
    -- last_ts 는 SimpleAggregateFunction(max) 이므로 WHERE 로 먼저 걸러도 argMax 결과는 정확하다
    SELECT visitor_id, argMaxMerge(last_zone) AS zone_id
    FROM mall.visitor_state
    WHERE last_ts >= now64(3) - INTERVAL 15 SECOND
    GROUP BY visitor_id
),
cnt AS
(
    SELECT zone_id, toUInt32(count()) AS visitors_now
    FROM cur
    GROUP BY zone_id
)
SELECT
    z.zone_id, z.floor, z.floor_name, z.zone_name, z.zone_label, z.zone_type, z.category,
    z.area_m2, z.center_lon, z.center_lat, z.polygon_json,
    c.visitors_now                                       AS visitors_now,
    round(c.visitors_now / z.area_m2 * 100, 2)           AS density_per_100m2
FROM mall.zones AS z
LEFT JOIN cnt AS c ON c.zone_id = z.zone_id;

-- 현재 위치: 방문객 1명 = 1행 (최근 15초 이내 측위가 있는 방문객)
CREATE OR REPLACE VIEW mall.v_current_positions ON CLUSTER ${CH_CLUSTER} AS
SELECT
    s.visitor_id                                         AS visitor_id,
    concat('V-', leftPad(toString(s.visitor_id % 1000000), 6, '0')) AS visitor_label,
    s.device_id                                          AS device_id,
    s.floor                                              AS floor,
    concat(toString(s.floor), 'F')                       AS floor_name,
    s.zone_id                                            AS zone_id,
    z.zone_name                                          AS zone_name,
    z.zone_type                                          AS zone_type,
    s.x                                                  AS x,
    s.y                                                  AS y,
    mall_lon(s.floor, s.x)                               AS lon,
    mall_lat(s.y)                                        AS lat,
    s.last_ts                                            AS last_ts,
    s.first_ts                                           AS first_ts,
    toUInt32(dateDiff('second', s.first_ts, s.last_ts))  AS stay_seconds
FROM
(
    SELECT
        visitor_id,
        any(device_id)          AS device_id,
        min(first_ts)           AS first_ts,
        max(last_ts)            AS last_ts,
        argMaxMerge(last_floor) AS floor,
        argMaxMerge(last_x)     AS x,
        argMaxMerge(last_y)     AS y,
        argMaxMerge(last_zone)  AS zone_id
    FROM mall.visitor_state
    WHERE visitor_id GLOBAL IN
    (
        SELECT visitor_id FROM mall.visitor_state WHERE last_ts >= now64(3) - INTERVAL 15 SECOND
    )
    GROUP BY visitor_id
) AS s
LEFT JOIN mall.zones AS z ON z.zone_id = s.zone_id;

-- 실시간 동선: 현재 몰 안에 있는 방문객의 최근 3분 궤적 (3초 평균으로 측위 노이즈를 완화)
--   path_json = [[lon,lat],...]  (Superset deck.gl Path, Line type = JSON)
CREATE OR REPLACE VIEW mall.v_paths_live ON CLUSTER ${CH_CLUSTER} AS
SELECT
    visitor_id,
    concat('V-', leftPad(toString(visitor_id % 1000000), 6, '0'))            AS visitor_label,
    argMax(fl, t)                                                            AS current_floor,
    concat(toString(argMax(fl, t)), 'F')                                     AS current_floor_name,
    toJSONString(arrayMap(p -> [p.2, p.3], arraySort(p -> p.1, groupArray((t, lon, lat))))) AS path_json,
    toUInt32(count())                                                        AS points,
    max(t)                                                                   AS last_ts
FROM
(
    SELECT
        visitor_id,
        toStartOfInterval(ts, INTERVAL 3 SECOND) AS t,
        argMax(floor, ts)                        AS fl,
        avg(mall_lon(floor, x))                  AS lon,
        avg(mall_lat(y))                         AS lat
    FROM mall.beacon_events
    WHERE ts >= now64(3) - INTERVAL 3 MINUTE
    GROUP BY visitor_id, t
)
GROUP BY visitor_id
HAVING last_ts >= now64(3) - INTERVAL 15 SECOND AND points >= 3;

-- 밀집도 heatmap: 최근 10분, 2m 격자, weight = 체류 인원·초
CREATE OR REPLACE VIEW mall.v_heat_10m ON CLUSTER ${CH_CLUSTER} AS
SELECT
    floor,
    concat(toString(floor), 'F')        AS floor_name,
    cell_x,
    cell_y,
    mall_lon(floor, cell_x * 2 + 1)     AS lon,
    mall_lat(cell_y * 2 + 1)            AS lat,
    sum(samples)                        AS weight
FROM mall.heat_grid_1m
WHERE minute >= now() - INTERVAL 10 MINUTE
GROUP BY floor, cell_x, cell_y;

-- 밀집도 (분 단위, Superset 시간 필터/리플레이용)
CREATE OR REPLACE VIEW mall.v_heat_1m ON CLUSTER ${CH_CLUSTER} AS
SELECT
    minute,
    mall_kst(minute)                    AS time_kst,
    floor,
    concat(toString(floor), 'F')        AS floor_name,
    cell_x,
    cell_y,
    mall_lon(floor, cell_x * 2 + 1)     AS lon,
    mall_lat(cell_y * 2 + 1)            AS lat,
    sum(samples)                        AS weight
FROM mall.heat_grid_1m
GROUP BY minute, floor, cell_x, cell_y;

-- 구역 x 분: 평균 체류 인원 / 순 방문자
--   진행 중인 "현재 분"은 경과 초로 나눠서 마지막 점이 꺼지는(dip) 현상을 막는다
CREATE OR REPLACE VIEW mall.v_zone_occupancy_1m ON CLUSTER ${CH_CLUSTER} AS
SELECT
    o.minute       AS minute,
    mall_kst(o.minute) AS time_kst,
    o.zone_id      AS zone_id,
    z.zone_name    AS zone_name,
    z.zone_label   AS zone_label,
    z.floor        AS floor,
    z.floor_name   AS floor_name,
    z.zone_type    AS zone_type,
    z.category     AS category,
    z.category_ko  AS category_ko,
    round(o.samples / if(o.minute >= toStartOfMinute(now()), greatest(dateDiff('second', o.minute, now()), 1), 60), 2) AS avg_occupancy,
    o.visitors     AS visitors
FROM
(
    SELECT minute, toString(zone_id) AS zone_id, sum(samples) AS samples, uniqMerge(visitors) AS visitors
    FROM mall.zone_occupancy_1m
    GROUP BY minute, zone_id
) AS o
INNER JOIN mall.zones AS z ON z.zone_id = o.zone_id;

-- 층 x 분: 평균 체류 인원
CREATE OR REPLACE VIEW mall.v_floor_occupancy_1m ON CLUSTER ${CH_CLUSTER} AS
SELECT
    minute,
    mall_kst(minute)             AS time_kst,
    floor,
    concat(toString(floor), 'F') AS floor_name,
    round(sum(samples) / if(minute >= toStartOfMinute(now()), greatest(dateDiff('second', minute, now()), 1), 60), 2) AS avg_occupancy
FROM mall.zone_occupancy_1m
GROUP BY minute, floor;

-- KPI 1행: 현재 인원 / 오늘 입장 / 오늘 평균 체류(분) / 1인당 매장 방문 수
CREATE OR REPLACE VIEW mall.v_kpi_live ON CLUSTER ${CH_CLUSTER} AS
WITH v AS
(
    SELECT visitor_id, min(first_ts) AS first_ts, max(last_ts) AS last_ts
    FROM mall.visitor_state
    GROUP BY visitor_id
    HAVING toDate(first_ts) = today()
),
sv AS
(
    SELECT visitor_id, zone_id
    FROM mall.store_visits
    GROUP BY visitor_id, zone_id
    HAVING sum(samples) >= 15 AND toDate(min(first_ts)) = today()
)
SELECT
    toUInt32(countIf(last_ts >= now64(3) - INTERVAL 15 SECOND))                    AS visitors_now,
    toUInt32(count())                                                               AS visitors_today,
    round(avgIf(dateDiff('second', first_ts, last_ts), last_ts < now64(3) - INTERVAL 15 SECOND) / 60, 1) AS avg_stay_min,
    round((SELECT count() FROM sv) / greatest(count(), 1), 2)                       AS stores_per_visitor
FROM v;

-- 매장 방문 상세 (15초 이상 머문 경우만 "방문"으로 인정 → 문 앞을 스친 노이즈 제거)
CREATE OR REPLACE VIEW mall.v_store_visits ON CLUSTER ${CH_CLUSTER} AS
SELECT
    s.visitor_id   AS visitor_id,
    s.zone_id      AS zone_id,
    z.zone_name    AS zone_name,
    z.zone_label   AS zone_label,
    z.floor        AS floor,
    z.floor_name   AS floor_name,
    z.category     AS category,
    z.category_ko  AS category_ko,
    s.first_ts     AS first_ts,
    s.last_ts      AS last_ts,
    s.dwell_s      AS dwell_s
FROM
(
    SELECT visitor_id, toString(zone_id) AS zone_id, min(first_ts) AS first_ts, max(last_ts) AS last_ts, sum(samples) AS dwell_s
    FROM mall.store_visits
    GROUP BY visitor_id, zone_id
    HAVING dwell_s >= 15
) AS s
INNER JOIN mall.zones AS z ON z.zone_id = s.zone_id;

-- 매장 -> 매장 이동 (최근 60분 동안 활동한 방문객의 방문 순서에서 연속된 두 매장)
--   방향성 있는 edge 목록 → Superset Graph Chart (source/target/moves)
CREATE OR REPLACE VIEW mall.v_store_flow_pairs ON CLUSTER ${CH_CLUSTER} AS
WITH seq AS
(
    SELECT visitor_id, arrayMap(p -> p.2, arraySort(p -> p.1, groupArray((first_ts, zone_id)))) AS stores
    FROM mall.v_store_visits
    WHERE last_ts >= now64(3) - INTERVAL 60 MINUTE
    GROUP BY visitor_id
    HAVING length(stores) >= 2
),
pairs AS
(
    SELECT pair.1 AS source_id, pair.2 AS target_id, toUInt32(count()) AS moves
    FROM seq
    ARRAY JOIN arrayZip(arrayPopBack(stores), arrayPopFront(stores)) AS pair
    GROUP BY source_id, target_id
)
SELECT
    p.source_id     AS source_id,
    p.target_id     AS target_id,
    s.zone_label    AS source,
    t.zone_label    AS target,
    s.floor_name    AS source_floor,
    t.floor_name    AS target_floor,
    s.category      AS source_category,
    t.category      AS target_category,
    p.moves         AS moves
FROM pairs AS p
INNER JOIN mall.zones AS s ON s.zone_id = p.source_id
INNER JOIN mall.zones AS t ON t.zone_id = p.target_id;

-- 단계별 흐름 (Sankey): 입구 → 1차 매장 → 2차 → 3차 → 4차
--   노드명에 단계를 붙여 순환(A→B→A)이 생기지 않게 함 (Sankey 는 DAG 만 그릴 수 있음)
CREATE OR REPLACE VIEW mall.v_store_flow_steps ON CLUSTER ${CH_CLUSTER} AS
WITH seq AS
(
    SELECT visitor_id, arraySlice(arrayMap(p -> p.2, arraySort(p -> p.1, groupArray((first_ts, zone_label)))), 1, 4) AS labels
    FROM mall.v_store_visits
    WHERE last_ts >= now64(3) - INTERVAL 60 MINUTE
    GROUP BY visitor_id
)
SELECT
    if(i = 1, '0 · 입구(1F 아트리움)', concat(toString(i - 1), ' · ', labels[i - 1])) AS source,
    concat(toString(i), ' · ', labels[i])                                            AS target,
    toUInt32(count())                                                               AS visitors
FROM seq
ARRAY JOIN arrayEnumerate(labels) AS i
GROUP BY source, target;

-- 매장 동시방문 연관도 (오늘): support / confidence / lift
CREATE OR REPLACE VIEW mall.v_store_affinity ON CLUSTER ${CH_CLUSTER} AS
WITH baskets AS
(
    SELECT visitor_id, arraySort(groupUniqArray(zone_label)) AS s
    FROM mall.v_store_visits
    WHERE toDate(first_ts) = today()
    GROUP BY visitor_id
),
total AS (SELECT count() AS n FROM baskets),
single AS
(
    SELECT store, count() AS cnt FROM baskets ARRAY JOIN s AS store GROUP BY store
),
pairs AS
(
    SELECT pair.1 AS store_a, pair.2 AS store_b, count() AS co_visitors
    FROM baskets
    ARRAY JOIN arrayFlatten(arrayMap(i -> arrayMap(j -> (s[i], s[j]), range(i + 1, length(s) + 1)), range(1, length(s) + 1))) AS pair
    GROUP BY store_a, store_b
)
SELECT
    p.store_a                                                    AS store_a,
    p.store_b                                                    AS store_b,
    toUInt32(p.co_visitors)                                      AS co_visitors,
    round(p.co_visitors / (SELECT n FROM total), 4)              AS support,
    round(p.co_visitors / a.cnt, 3)                              AS confidence_a_to_b,
    round(p.co_visitors * (SELECT n FROM total) / (a.cnt * b.cnt), 2) AS lift
FROM pairs AS p
INNER JOIN single AS a ON a.store = p.store_a
INNER JOIN single AS b ON b.store = p.store_b;

-- 카테고리 단계별 흐름 (Sankey 권장): 입구 → 1차 → 2차 → 3차 → 4차 (카테고리 8종이라 노드 수가 적어 읽기 쉬움)
CREATE OR REPLACE VIEW mall.v_category_flow_steps ON CLUSTER ${CH_CLUSTER} AS
WITH seq AS
(
    SELECT visitor_id, arraySlice(arrayMap(p -> p.2, arraySort(p -> p.1, groupArray((first_ts, category_ko)))), 1, 4) AS cats
    FROM mall.v_store_visits
    WHERE last_ts >= now64(3) - INTERVAL 60 MINUTE
    GROUP BY visitor_id
)
SELECT
    if(i = 1, '입구', concat(toString(i - 1), '차 ', cats[i - 1])) AS source,
    concat(toString(i), '차 ', cats[i])                             AS target,
    toUInt32(count())                                              AS visitors
FROM seq
ARRAY JOIN arrayEnumerate(cats) AS i
GROUP BY source, target;
