-- =====================================================================
-- 03. 원천 위치 이벤트 (비콘 측위 결과, 방문객당 1초 1건)
--   beacon_events_local : 샤드별 실제 저장소 (ReplicatedMergeTree, 샤드당 레플리카 2개)
--   beacon_events       : Distributed (visitor_id 로 샤딩 => 한 방문객의 데이터는 항상 같은 샤드)
-- =====================================================================

CREATE TABLE IF NOT EXISTS mall.beacon_events_local ON CLUSTER ${CH_CLUSTER}
(
    ts          DateTime64(3, 'Asia/Seoul')  CODEC(DoubleDelta, ZSTD(1)),
    visitor_id  UInt64,
    device_id   String                       COMMENT '방문객 스마트폰/태그 MAC',
    floor       UInt8,
    x           Float32                      COMMENT '측위 x (m, 0~120) - 오차 포함',
    y           Float32                      COMMENT '측위 y (m, 0~60)  - 오차 포함',
    accuracy_m  Float32                      COMMENT '측위 추정 오차 (m)',
    beacon_id   LowCardinality(String)       COMMENT '가장 가까운(신호 최강) 비콘',
    rssi        Int16                        COMMENT 'dBm',
    -- 적재 시점에 Polygon Dictionary 로 구역을 계산 (오차로 건물 밖에 찍힌 점은 경계 안으로 보정)
    zone_id     LowCardinality(String) DEFAULT dictGetOrDefault('mall.zone_dict', 'zone_id',
                    tuple(mall_gx(floor, least(greatest(x, 0.01), 119.99)), toFloat64(least(greatest(y, 0.01), 59.99))), '')
)
ENGINE = ReplicatedMergeTree('/clickhouse/tables/{shard}/mall/beacon_events_local', '{replica}')
PARTITION BY toYYYYMMDD(ts)
ORDER BY (toStartOfTenMinutes(ts), visitor_id, ts)
TTL toDateTime(ts) + INTERVAL 7 DAY;

CREATE TABLE IF NOT EXISTS mall.beacon_events ON CLUSTER ${CH_CLUSTER}
AS mall.beacon_events_local
ENGINE = Distributed(${CH_CLUSTER}, mall, beacon_events_local, visitor_id);
