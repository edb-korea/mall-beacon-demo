-- =====================================================================
-- 02. 몰 레이아웃(구역 마스터) + 좌표 -> 구역 Polygon Dictionary
-- ---------------------------------------------------------------------
--  한 층 120m x 60m, 3개 층 동일 평면, 층당 15개 구역 (매장 10 + 공용 5) = 45개
--
--   y=60 ┌────────┬────────┬────────┬────────┬────────┐
--        │  S01   │  S02   │  S03   │  S04   │  S05   │   매장(상단, 출입문 y=40)
--   y=40 ├────────┴──┬─────┼────────┼─────┬──┴────────┤
--        │ CW 서측복도 │ EW  │ AT     │ EE  │ CE 동측복도 │   공용 통로 (보행 레인 y≈30)
--        │  (0~36)   │에스컬│아트리움 │에스컬│ (84~120)  │   1F-AT = 정문 출입구
--   y=20 ├────────┬──┴─────┼────────┼─────┴──┬────────┤
--        │  S06   │  S07   │  S08   │  S09   │  S10   │   매장(하단, 출입문 y=20)
--   y=0  └────────┴────────┴────────┴────────┴────────┘
--        x=0     24       48       72       96      120
--
--  * 데이터가 45행뿐인 정적 마스터라서 VALUES 기반 VIEW 로 만들어 ON CLUSTER 로
--    모든 인스턴스(6개)에 동일하게 배포합니다. (복제/동기화 필요 없음)
--  * 시뮬레이터도 이 VIEW 를 읽어서 레이아웃을 구성합니다 (Single Source of Truth).
--  * popularity = 시뮬레이터가 매장을 고를 때 쓰는 인기도 가중치
-- =====================================================================

CREATE OR REPLACE VIEW mall.zones ON CLUSTER ${CH_CLUSTER} AS
SELECT
    zone_id,
    floor,
    concat(toString(floor), 'F')                                   AS floor_name,
    zone_name,
    concat(toString(floor), 'F ', zone_name)                      AS zone_label,
    zone_type,
    category,
    transform(category,
        ['Beauty', 'Fashion', 'Accessory', 'Sports', 'Kids', 'Food', 'Entertainment', 'Living', 'Common'],
        ['뷰티', '패션', '잡화', '스포츠', '키즈', 'F&B', '엔터테인먼트', '리빙', '공용'], category) AS category_ko,
    x_min, y_min, x_max, y_max,
    (x_max - x_min) * (y_max - y_min)                             AS area_m2,
    (x_min + x_max) / 2                                           AS cx,
    (y_min + y_max) / 2                                           AS cy,
    -- 매장 출입문 좌표 (상단 매장은 y=40, 하단 매장은 y=20 에 문이 있음)
    (x_min + x_max) / 2                                           AS door_x,
    multiIf(zone_type != 'store', (y_min + y_max) / 2, y_min >= 40, 40., 20.) AS door_y,
    popularity,
    -- 지도용 좌표
    mall_lon(floor, (x_min + x_max) / 2)                          AS center_lon,
    mall_lat((y_min + y_max) / 2)                                 AS center_lat,
    toJSONString([
        [mall_lon(floor, x_min), mall_lat(y_min)],
        [mall_lon(floor, x_max), mall_lat(y_min)],
        [mall_lon(floor, x_max), mall_lat(y_max)],
        [mall_lon(floor, x_min), mall_lat(y_max)],
        [mall_lon(floor, x_min), mall_lat(y_min)]
    ])                                                            AS polygon_json
FROM values(
    'zone_id String, floor UInt8, zone_name String, zone_type String, category String,
     x_min Float64, y_min Float64, x_max Float64, y_max Float64, popularity Float64',
        ('1F-S01', 1, '뷰티 하우스', 'store', 'Beauty', 0, 40, 24, 60, 1.4),
        ('1F-S02', 1, '코스메틱 랩', 'store', 'Beauty', 24, 40, 48, 60, 1.2),
        ('1F-S03', 1, '주얼리 갤러리', 'store', 'Accessory', 48, 40, 72, 60, 0.7),
        ('1F-S04', 1, '럭셔리 백', 'store', 'Accessory', 72, 40, 96, 60, 0.8),
        ('1F-S05', 1, '슈즈 스튜디오', 'store', 'Fashion', 96, 40, 120, 60, 0.9),
        ('1F-S06', 1, '카페 아트리움', 'store', 'Food', 0, 0, 24, 20, 1.3),
        ('1F-S07', 1, '베이커리 1번가', 'store', 'Food', 24, 0, 48, 20, 1.0),
        ('1F-S08', 1, '아이웨어 샵', 'store', 'Accessory', 48, 0, 72, 20, 0.5),
        ('1F-S09', 1, '드럭스토어', 'store', 'Beauty', 72, 0, 96, 20, 1.1),
        ('1F-S10', 1, '플라워&기프트', 'store', 'Living', 96, 0, 120, 20, 0.5),
        ('1F-CW', 1, '서측 복도', 'corridor', 'Common', 0, 20, 36, 40, 0.0),
        ('1F-EW', 1, '서측 에스컬레이터', 'escalator', 'Common', 36, 20, 48, 40, 0.0),
        ('1F-AT', 1, '아트리움(정문 출입구)', 'atrium', 'Common', 48, 20, 72, 40, 0.0),
        ('1F-EE', 1, '동측 에스컬레이터', 'escalator', 'Common', 72, 20, 84, 40, 0.0),
        ('1F-CE', 1, '동측 복도', 'corridor', 'Common', 84, 20, 120, 40, 0.0),
        ('2F-S01', 2, '여성 캐주얼', 'store', 'Fashion', 0, 40, 24, 60, 1.2),
        ('2F-S02', 2, '남성 클래식', 'store', 'Fashion', 24, 40, 48, 60, 0.7),
        ('2F-S03', 2, 'SPA 패션', 'store', 'Fashion', 48, 40, 72, 60, 1.6),
        ('2F-S04', 2, '데님 랩', 'store', 'Fashion', 72, 40, 96, 60, 0.8),
        ('2F-S05', 2, '아웃도어', 'store', 'Sports', 96, 40, 120, 60, 0.9),
        ('2F-S06', 2, '스포츠 슈즈', 'store', 'Sports', 0, 0, 24, 20, 1.1),
        ('2F-S07', 2, '애슬레저', 'store', 'Sports', 24, 0, 48, 20, 0.8),
        ('2F-S08', 2, '언더웨어', 'store', 'Fashion', 48, 0, 72, 20, 0.6),
        ('2F-S09', 2, '키즈 패션', 'store', 'Kids', 72, 0, 96, 20, 0.7),
        ('2F-S10', 2, '워치 부티크', 'store', 'Accessory', 96, 0, 120, 20, 0.5),
        ('2F-CW', 2, '서측 복도', 'corridor', 'Common', 0, 20, 36, 40, 0.0),
        ('2F-EW', 2, '서측 에스컬레이터', 'escalator', 'Common', 36, 20, 48, 40, 0.0),
        ('2F-AT', 2, '아트리움', 'atrium', 'Common', 48, 20, 72, 40, 0.0),
        ('2F-EE', 2, '동측 에스컬레이터', 'escalator', 'Common', 72, 20, 84, 40, 0.0),
        ('2F-CE', 2, '동측 복도', 'corridor', 'Common', 84, 20, 120, 40, 0.0),
        ('3F-S01', 3, '일렉트로닉스', 'store', 'Living', 0, 40, 24, 60, 1.2),
        ('3F-S02', 3, '북스&문구', 'store', 'Living', 24, 40, 48, 60, 0.9),
        ('3F-S03', 3, '리빙&홈', 'store', 'Living', 48, 40, 72, 60, 0.8),
        ('3F-S04', 3, '토이 킹덤', 'store', 'Kids', 72, 40, 96, 60, 0.8),
        ('3F-S05', 3, '푸드코트', 'store', 'Food', 96, 40, 120, 60, 1.8),
        ('3F-S06', 3, '한식 다이닝', 'store', 'Food', 0, 0, 24, 20, 1.0),
        ('3F-S07', 3, '디저트 카페', 'store', 'Food', 24, 0, 48, 20, 1.1),
        ('3F-S08', 3, 'VR 게임존', 'store', 'Entertainment', 48, 0, 72, 20, 0.7),
        ('3F-S09', 3, '시네마', 'store', 'Entertainment', 72, 0, 96, 20, 1.2),
        ('3F-S10', 3, '펫 라운지', 'store', 'Living', 96, 0, 120, 20, 0.4),
        ('3F-CW', 3, '서측 복도', 'corridor', 'Common', 0, 20, 36, 40, 0.0),
        ('3F-EW', 3, '서측 에스컬레이터', 'escalator', 'Common', 36, 20, 48, 40, 0.0),
        ('3F-AT', 3, '아트리움', 'atrium', 'Common', 48, 20, 72, 40, 0.0),
        ('3F-EE', 3, '동측 에스컬레이터', 'escalator', 'Common', 72, 20, 84, 40, 0.0),
        ('3F-CE', 3, '동측 복도', 'corridor', 'Common', 84, 20, 120, 40, 0.0)
);

-- 좌표(층, x, y) -> zone_id 조회용 Polygon Dictionary
--   층을 x축으로 135m 씩 밀어낸 "전역 좌표(gx, y)" 위에 45개 사각형을 올려두고 point-in-polygon 으로 찾습니다.
--   * key 는 MultiPolygon(Array(Array(Array(Tuple)))) 형식 + LAYOUT(POLYGON()) 사용
--     (26.6 Antalya 에서 단순 Polygon 형식 / STORE_POLYGON_KEY_COLUMN 옵션 조합은 조회 결과가
--      비거나 틀리게 나오는 것을 확인함 → 45개 구역 전수 검증한 조합만 사용)
--   (원천 데이터가 VIEW 라서 로컬 쿼리이지만 인증이 필요하므로 USER/PASSWORD 를 지정)
CREATE OR REPLACE DICTIONARY mall.zone_dict ON CLUSTER ${CH_CLUSTER}
(
    key      Array(Array(Array(Tuple(Float64, Float64)))),   -- MultiPolygon 형식
    zone_id  String
)
PRIMARY KEY key
SOURCE(CLICKHOUSE(
    QUERY 'SELECT [[[(mall_gx(floor, x_min), y_min), (mall_gx(floor, x_max), y_min), (mall_gx(floor, x_max), y_max), (mall_gx(floor, x_min), y_max)]]] AS key, zone_id FROM mall.zones'
    USER '${CH_USER}' PASSWORD '${CH_PASSWORD}'
))
LIFETIME(0)
LAYOUT(POLYGON());
