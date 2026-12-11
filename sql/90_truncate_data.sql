-- 데이터만 초기화 (스키마 유지) - 시연 전 깨끗한 상태로 만들 때
TRUNCATE TABLE IF EXISTS mall.beacon_events_local     ON CLUSTER ${CH_CLUSTER} SYNC;
TRUNCATE TABLE IF EXISTS mall.visitor_state_local     ON CLUSTER ${CH_CLUSTER} SYNC;
TRUNCATE TABLE IF EXISTS mall.zone_occupancy_1m_local ON CLUSTER ${CH_CLUSTER} SYNC;
TRUNCATE TABLE IF EXISTS mall.heat_grid_1m_local      ON CLUSTER ${CH_CLUSTER} SYNC;
TRUNCATE TABLE IF EXISTS mall.store_visits_local      ON CLUSTER ${CH_CLUSTER} SYNC;
