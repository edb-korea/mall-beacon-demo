-- =====================================================================
-- 04. 실시간 집계: 샤드-로컬 Materialized View
-- ---------------------------------------------------------------------
--  * beacon_events_local 에 INSERT 되는 블록마다 MV 가 즉시 실행되어 집계 테이블(_local)에 기록
--  * 원천과 집계가 같은 샤딩 키(visitor_id) => MV 는 같은 샤드의 _local 에 직접 쓴다 (네트워크 홉 없음)
--  * 집계 테이블도 Replicated => 레플리카에 자동 복제, 조회는 Distributed 테이블로 전 샤드 병합
--
--   mv_visitor_state   -> visitor_state      방문객별 최신 위치/첫·마지막 시각   (현재 위치, 동선, KPI)
--   mv_zone_occupancy  -> zone_occupancy_1m  분 x 구역 체류 인원/순 방문자      (도면 혼잡도 추이, 구역 heatmap)
--   mv_heat_grid       -> heat_grid_1m       분 x 층 x 2m 격자 밀집도            (밀집도 heatmap)
--   mv_store_visits    -> store_visits       방문객 x 매장 체류 (첫/마지막/초)   (매장 간 흐름, 관계 그래프)
-- =====================================================================

-- ---------- 1) 방문객 상태 ----------
CREATE TABLE IF NOT EXISTS mall.visitor_state_local ON CLUSTER ${CH_CLUSTER}
(
    visitor_id  UInt64,
    device_id   SimpleAggregateFunction(any, String),
    first_ts    SimpleAggregateFunction(min, DateTime64(3, 'Asia/Seoul')),
    last_ts     SimpleAggregateFunction(max, DateTime64(3, 'Asia/Seoul')),
    last_floor  AggregateFunction(argMax, UInt8,   DateTime64(3, 'Asia/Seoul')),
    last_x      AggregateFunction(argMax, Float32, DateTime64(3, 'Asia/Seoul')),
    last_y      AggregateFunction(argMax, Float32, DateTime64(3, 'Asia/Seoul')),
    last_zone   AggregateFunction(argMax, String,  DateTime64(3, 'Asia/Seoul')),
    samples     SimpleAggregateFunction(sum, UInt64)
)
ENGINE = ReplicatedAggregatingMergeTree('/clickhouse/tables/{shard}/mall/visitor_state_local', '{replica}')
ORDER BY visitor_id
TTL toDateTime(last_ts) + INTERVAL 3 DAY;

CREATE TABLE IF NOT EXISTS mall.visitor_state ON CLUSTER ${CH_CLUSTER}
AS mall.visitor_state_local
ENGINE = Distributed(${CH_CLUSTER}, mall, visitor_state_local, visitor_id);

CREATE MATERIALIZED VIEW IF NOT EXISTS mall.mv_visitor_state ON CLUSTER ${CH_CLUSTER}
TO mall.visitor_state_local AS
SELECT
    visitor_id,
    any(device_id)                     AS device_id,
    min(ts)                            AS first_ts,
    max(ts)                            AS last_ts,
    argMaxState(floor, ts)             AS last_floor,
    argMaxState(x, ts)                 AS last_x,
    argMaxState(y, ts)                 AS last_y,
    argMaxState(toString(zone_id), ts) AS last_zone,
    count()                            AS samples
FROM mall.beacon_events_local
GROUP BY visitor_id;

-- ---------- 2) 분 x 구역 체류 ----------
--  samples = 그 분 동안 해당 구역에서 찍힌 1초 측위 건수 = "체류 인원·초"
--  => samples / 60 = 그 분의 평균 체류 인원 (구역끼리 더해도 정확한 가산 지표)
CREATE TABLE IF NOT EXISTS mall.zone_occupancy_1m_local ON CLUSTER ${CH_CLUSTER}
(
    minute    DateTime('Asia/Seoul'),
    zone_id   LowCardinality(String),
    floor     UInt8,
    samples   SimpleAggregateFunction(sum, UInt64),
    visitors  AggregateFunction(uniq, UInt64)
)
ENGINE = ReplicatedAggregatingMergeTree('/clickhouse/tables/{shard}/mall/zone_occupancy_1m_local', '{replica}')
PARTITION BY toYYYYMMDD(minute)
ORDER BY (minute, zone_id, floor)
TTL minute + INTERVAL 30 DAY;

CREATE TABLE IF NOT EXISTS mall.zone_occupancy_1m ON CLUSTER ${CH_CLUSTER}
AS mall.zone_occupancy_1m_local
ENGINE = Distributed(${CH_CLUSTER}, mall, zone_occupancy_1m_local, rand());

CREATE MATERIALIZED VIEW IF NOT EXISTS mall.mv_zone_occupancy ON CLUSTER ${CH_CLUSTER}
TO mall.zone_occupancy_1m_local AS
SELECT
    toStartOfMinute(ts)   AS minute,
    zone_id,
    floor,
    count()               AS samples,
    uniqState(visitor_id) AS visitors
FROM mall.beacon_events_local
WHERE zone_id != ''
GROUP BY minute, zone_id, floor;

-- ---------- 3) 분 x 층 x 2m 격자 ----------
CREATE TABLE IF NOT EXISTS mall.heat_grid_1m_local ON CLUSTER ${CH_CLUSTER}
(
    minute   DateTime('Asia/Seoul'),
    floor    UInt8,
    cell_x   UInt8   COMMENT 'x / 2m (0~59)',
    cell_y   UInt8   COMMENT 'y / 2m (0~29)',
    samples  SimpleAggregateFunction(sum, UInt64)
)
ENGINE = ReplicatedAggregatingMergeTree('/clickhouse/tables/{shard}/mall/heat_grid_1m_local', '{replica}')
PARTITION BY toYYYYMMDD(minute)
ORDER BY (minute, floor, cell_x, cell_y)
TTL minute + INTERVAL 30 DAY;

CREATE TABLE IF NOT EXISTS mall.heat_grid_1m ON CLUSTER ${CH_CLUSTER}
AS mall.heat_grid_1m_local
ENGINE = Distributed(${CH_CLUSTER}, mall, heat_grid_1m_local, rand());

CREATE MATERIALIZED VIEW IF NOT EXISTS mall.mv_heat_grid ON CLUSTER ${CH_CLUSTER}
TO mall.heat_grid_1m_local AS
SELECT
    toStartOfMinute(ts)                                         AS minute,
    floor,
    toUInt8(least(greatest(floor(x / 2), 0), 59))               AS cell_x,
    toUInt8(least(greatest(floor(y / 2), 0), 29))               AS cell_y,
    count()                                                     AS samples
FROM mall.beacon_events_local
GROUP BY minute, floor, cell_x, cell_y;

-- ---------- 4) 방문객 x 매장 체류 ----------
CREATE TABLE IF NOT EXISTS mall.store_visits_local ON CLUSTER ${CH_CLUSTER}
(
    visitor_id  UInt64,
    zone_id     LowCardinality(String),
    first_ts    SimpleAggregateFunction(min, DateTime64(3, 'Asia/Seoul')),
    last_ts     SimpleAggregateFunction(max, DateTime64(3, 'Asia/Seoul')),
    samples     SimpleAggregateFunction(sum, UInt64)   COMMENT '체류 초 (1초 1건)'
)
ENGINE = ReplicatedAggregatingMergeTree('/clickhouse/tables/{shard}/mall/store_visits_local', '{replica}')
ORDER BY (visitor_id, zone_id)
TTL toDateTime(last_ts) + INTERVAL 7 DAY;

CREATE TABLE IF NOT EXISTS mall.store_visits ON CLUSTER ${CH_CLUSTER}
AS mall.store_visits_local
ENGINE = Distributed(${CH_CLUSTER}, mall, store_visits_local, visitor_id);

CREATE MATERIALIZED VIEW IF NOT EXISTS mall.mv_store_visits ON CLUSTER ${CH_CLUSTER}
TO mall.store_visits_local AS
SELECT
    visitor_id,
    zone_id,
    min(ts)  AS first_ts,
    max(ts)  AS last_ts,
    count()  AS samples
FROM mall.beacon_events_local
WHERE match(zone_id, '^[0-9]F-S[0-9]+$')
GROUP BY visitor_id, zone_id;
