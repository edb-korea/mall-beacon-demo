-- =====================================================================
-- 06. Superset 전용 읽기 전용 계정
--   readonly = 2 : SELECT 만 가능, 단 Superset/드라이버가 보내는 세션 SETTINGS 는 허용
--   CREATE TEMPORARY TABLE : GLOBAL IN 실행에 필요
-- =====================================================================
CREATE USER IF NOT EXISTS ${RO_USER} ON CLUSTER ${CH_CLUSTER}
    IDENTIFIED WITH sha256_password BY '${RO_PASSWORD}'
    DEFAULT DATABASE mall
    SETTINGS readonly = 2;

GRANT ON CLUSTER ${CH_CLUSTER} SELECT, dictGet ON mall.* TO ${RO_USER};
GRANT ON CLUSTER ${CH_CLUSTER} CREATE TEMPORARY TABLE ON *.* TO ${RO_USER};
