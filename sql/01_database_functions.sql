-- =====================================================================
-- 01. 데이터베이스 + 좌표 변환 UDF
--   ${CH_CLUSTER} 등 ${VAR} 표기는 tools/ch_apply.py 가 .env 값으로 치환합니다.
-- =====================================================================

CREATE DATABASE IF NOT EXISTS mall ON CLUSTER ${CH_CLUSTER};

-- 몰 좌표(m) -> 지도 좌표(경도/위도) 변환
--   * 한 층 = 120m x 60m, 3개 층을 지도 위에 "가로로 나란히" 배치 (층 간격 15m => 층당 135m 오프셋)
--   * 기준점(0,0) = 위도 37.5233, 경도 127.0798 (가상 위치: 잠실 앞 한강 수면 위)
--     → OSM 배경지도가 물(단색)이라 도면/heatmap 이 깔끔하게 보인다
--   * 위도 1도 ≈ 110,960m, 경도 1도 ≈ 88,310m (위도 37.5° 기준)
-- Superset deck.gl 차트는 위경도만 이해하므로, 실내 좌표를 이 함수로 변환해서 보여줍니다.
CREATE OR REPLACE FUNCTION mall_gx ON CLUSTER ${CH_CLUSTER}
    AS (floor, x) -> toFloat64(x) + (toFloat64(floor) - 1) * 135;

CREATE OR REPLACE FUNCTION mall_lon ON CLUSTER ${CH_CLUSTER}
    AS (floor, x) -> 127.0798 + (toFloat64(x) + (toFloat64(floor) - 1) * 135) / 88310.0;

CREATE OR REPLACE FUNCTION mall_lat ON CLUSTER ${CH_CLUSTER}
    AS (y) -> 37.5233 + toFloat64(y) / 110960.0;

-- Superset 은 시간 값을 UTC 로 표시하므로, KST 벽시계 시각을 그대로 보여주기 위한 변환
--   (KST 13:05 → 'UTC 13:05' 로 재해석. 화면 표시 전용, 필터는 원래 시간 컬럼으로 할 것)
CREATE OR REPLACE FUNCTION mall_kst ON CLUSTER ${CH_CLUSTER}
    AS (t) -> toDateTime(toString(toDateTime(t, 'Asia/Seoul')), 'UTC');
