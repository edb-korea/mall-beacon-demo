#!/usr/bin/env python3
"""
Superset 6.x 자동 구성: DB 연결 → 데이터셋(v_* VIEW) → 차트 → 대시보드

  * Superset REST API 사용 (JWT 로그인 + CSRF 토큰)
  * 이름 기준으로 이미 있으면 UPDATE, 없으면 CREATE → 여러 번 실행해도 중복 생성되지 않음
  * 접속 정보는 .env (SUPERSET_URL / SUPERSET_USER / SUPERSET_PASSWORD / RO_USER / RO_PASSWORD / SUPERSET_CH_HOST)

사용 예)
  python3 superset/provision_superset.py
  python3 superset/provision_superset.py --url http://10.0.8.192:8088 --password '...'
  python3 superset/provision_superset.py --map-style 'https://tile.openstreetmap.org/{z}/{x}/{y}.png'
"""
import argparse
import json
import sys
import uuid
from pathlib import Path
from urllib.parse import quote_plus

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from common import load_env, env  # noqa: E402

DB_NAME = "ClickHouse - Mall Beacon"
DASHBOARD_TITLE = "쇼핑몰 비콘 실시간 동선 분석"
DASHBOARD_SLUG = "mall-beacon-live"

# 지도: 3개 층(가로 390m x 세로 60m, 한강 수면 위 가상 좌표)이 한 화면에 들어오도록
#   VIEWPORT      : 대시보드 반폭(6칸) 차트용
#   VIEWPORT_WIDE : 대시보드 전체폭(12칸) 차트용
CENTER = {"longitude": 127.08201, "latitude": 37.52357}
VIEWPORT = {**CENTER, "zoom": 16.7, "bearing": 0, "pitch": 0}
VIEWPORT_WIDE = {**CENTER, "zoom": 17.75, "bearing": 0, "pitch": 0}
# Superset 6.x 기본 제공 배경지도 중 API 키 없이 쓸 수 있는 OSM 타일
#   (Carto dark 'tile://https://a.basemaps.cartocdn.com/dark_all/...' 는 현재 API 키 워터마크가 나옴)
OSM_MAP = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"

LIVE_DATASETS = [  # 실시간 → Superset 캐시 사용 안 함 (-1)
    "v_zone_live", "v_current_positions", "v_paths_live", "v_heat_10m", "v_kpi_live",
    "v_zone_occupancy_1m", "v_floor_occupancy_1m", "v_store_flow_pairs", "v_store_flow_steps",
    "v_store_affinity", "v_store_visits", "v_heat_1m", "v_category_flow_steps",
]
STATIC_DATASETS = ["v_zones"]
TEMPORAL = {"v_zone_occupancy_1m": "time_kst", "v_floor_occupancy_1m": "time_kst", "v_heat_1m": "time_kst",
            "v_store_visits": "first_ts", "v_current_positions": "last_ts", "v_paths_live": "last_ts"}


def sql_metric(expr, label):
    return {"expressionType": "SQL", "sqlExpression": expr, "label": label,
            "optionName": "metric_" + uuid.uuid4().hex[:12]}


# --------------------------------------------------------------------------- API client
class Superset:
    def __init__(self, url, user, password):
        self.url = url.rstrip("/")
        self.s = requests.Session()
        r = self.s.post(f"{self.url}/api/v1/security/login",
                        json={"username": user, "password": password, "provider": "db", "refresh": True}, timeout=30)
        if r.status_code != 200:
            raise SystemExit(f"Superset 로그인 실패 ({r.status_code}): {r.text[:200]}\n"
                             f"→ SUPERSET_USER / SUPERSET_PASSWORD 를 확인하세요.")
        self.s.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
        r = self.s.get(f"{self.url}/api/v1/security/csrf_token/", timeout=30)
        r.raise_for_status()
        self.s.headers["X-CSRFToken"] = r.json()["result"]
        self.s.headers["Referer"] = self.url

    def req(self, method, path, **kw):
        r = self.s.request(method, f"{self.url}/api/v1/{path}", timeout=60, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:500]}")
        return r.json() if r.text else {}

    def find(self, resource, col, value):
        """이름으로 id 찾기. (eq 필터는 '+' 등 특수문자가 있으면 실패하는 경우가 있어 목록을 받아 직접 비교)"""
        page = 0
        while True:
            q = json.dumps({"columns": ["id", col], "page": page, "page_size": 100})
            res = self.req("GET", f"{resource}/?q={quote_plus(q)}").get("result", [])
            for r in res:
                if r.get(col) == value:
                    return r["id"]
            if len(res) < 100:
                return None
            page += 1


# --------------------------------------------------------------------------- 1) DB 연결
def ensure_database(ss, a):
    uri = (f"clickhousedb://{quote_plus(a.ro_user)}:{quote_plus(a.ro_password)}"
           f"@{a.ch_host}:{a.ch_port}/mall")
    payload = {
        "database_name": DB_NAME,
        "sqlalchemy_uri": uri,
        "expose_in_sqllab": True,
        "allow_run_async": False,
        "allow_ctas": False,
        "allow_cvas": False,
        "allow_dml": False,
        "cache_timeout": None,
        "extra": json.dumps({"metadata_params": {}, "engine_params": {}, "schemas_allowed_for_file_upload": []}),
    }
    # 연결 테스트
    try:
        ss.req("POST", "database/test_connection/", json={k: payload[k] for k in ("database_name", "sqlalchemy_uri")})
        print(f"  [db] 연결 테스트 OK: clickhousedb://{a.ro_user}:***@{a.ch_host}:{a.ch_port}/mall")
    except RuntimeError as e:
        raise SystemExit(f"  [db] 연결 테스트 실패 → Superset 에 clickhouse-connect 설치 여부 / 방화벽 / 계정 확인\n  {e}")
    db_id = ss.find("database", "database_name", DB_NAME)
    if db_id:
        ss.req("PUT", f"database/{db_id}", json=payload)
        print(f"  [db] updated id={db_id}")
    else:
        db_id = ss.req("POST", "database/", json=payload)["id"]
        print(f"  [db] created id={db_id}")
    return db_id


# --------------------------------------------------------------------------- 2) 데이터셋
def ensure_datasets(ss, db_id):
    ids = {}
    for name in STATIC_DATASETS + LIVE_DATASETS:
        q = json.dumps({"filters": [{"col": "table_name", "opr": "eq", "value": name},
                                    {"col": "database", "opr": "rel_o_m", "value": db_id}]})
        res = ss.req("GET", f"dataset/?q={quote_plus(q)}").get("result", [])
        if res:
            ds_id = res[0]["id"]
            ss.req("PUT", f"dataset/{ds_id}/refresh")          # VIEW 컬럼 변경 반영
        else:
            ds_id = ss.req("POST", "dataset/", json={"database": db_id, "schema": "mall", "table_name": name})["id"]
        upd = {"cache_timeout": -1 if name in LIVE_DATASETS else 3600}
        if name in TEMPORAL:
            upd["main_dttm_col"] = TEMPORAL[name]
        ss.req("PUT", f"dataset/{ds_id}", json=upd)
        # 시간 컬럼 is_dttm 표시
        if name in TEMPORAL:
            ds = ss.req("GET", f"dataset/{ds_id}")["result"]
            cols = []
            for c in ds["columns"]:
                cols.append({"id": c["id"], "column_name": c["column_name"],
                             "is_dttm": c["column_name"] == TEMPORAL[name] or bool(c.get("is_dttm")),
                             "type": c.get("type"), "filterable": True, "groupby": True})
            ss.req("PUT", f"dataset/{ds_id}?override_columns=false", json={"columns": cols})
        ids[name] = ds_id
        print(f"  [dataset] {name:<24} id={ds_id}")
    return ids


# --------------------------------------------------------------------------- 3) 차트 정의
def sql_filter(expr):
    return {"expressionType": "SQL", "sqlExpression": expr, "clause": "WHERE",
            "filterOptionName": "f_" + uuid.uuid4().hex[:10]}


def chart_specs(ds, map_style):
    base_map = {"mapbox_style": map_style, "viewport": VIEWPORT, "autozoom": False}
    # 시간 필터는 실제 시각(minute) 기준 SQL 로, X축 표시는 KST 벽시계(time_kst) 로
    last_60m = sql_filter("minute >= now() - INTERVAL 60 MINUTE")
    kpi = lambda col, label, fmt: {  # noqa: E731
        "viz_type": "big_number_total",
        "metric": sql_metric(f"MAX({col})", label),
        "subheader": "", "header_font_size": 0.4, "subheader_font_size": 0.15,
        "y_axis_format": fmt, "time_range": "No filter", "adhoc_filters": [],
    }
    specs = [
        # ---------------- KPI (Big Number)
        ("KPI · 현재 체류 인원", "v_kpi_live", kpi("visitors_now", "현재 체류 인원", ",d")),
        ("KPI · 오늘 누적 방문객", "v_kpi_live", kpi("visitors_today", "오늘 누적 방문객", ",d")),
        ("KPI · 평균 체류시간(분)", "v_kpi_live", kpi("avg_stay_min", "평균 체류(분)", ".1f")),
        ("KPI · 1인당 방문 매장 수", "v_kpi_live", kpi("stores_per_visitor", "1인당 방문 매장", ".2f")),

        # ---------------- ① 건물 도면 (오버레이 바닥층)
        ("① 건물 도면 (3개 층)", "v_zones", {
            "viz_type": "deck_polygon", **base_map,
            "line_column": "polygon_json", "line_type": "json", "reverse_long_lat": False,
            "metric": sql_metric("MAX(type_rank)", "구역 유형"),
            "point_radius_fixed": {"type": "fix", "value": 0},     # elevation (멀티레이어에서 필수)
            "color_scheme_type": "linear_palette", "linear_color_scheme": "blue_white_yellow",
            "filled": True, "stroked": True, "extruded": False, "line_width": 1, "line_width_unit": "pixels",
            "stroke_color_picker": {"r": 200, "g": 200, "b": 200, "a": 1},
            "opacity": 35, "num_buckets": 4, "legend_position": None, "row_limit": 100,
            "js_columns": ["zone_label", "zone_type"], "adhoc_filters": [], "time_range": "No filter",
        }),
        # ---------------- ② 도면 혼잡도
        ("② 도면 혼잡도 (구역별 현재 인원)", "v_zone_live", {
            "viz_type": "deck_polygon", **base_map,
            "line_column": "polygon_json", "line_type": "json", "reverse_long_lat": False,
            "metric": sql_metric("SUM(visitors_now)", "현재 인원"),
            "point_radius_fixed": {"type": "fix", "value": 0},
            "color_scheme_type": "linear_palette", "linear_color_scheme": "schemeYlOrRd",
            "filled": True, "stroked": True, "extruded": False, "line_width": 1, "line_width_unit": "pixels",
            "stroke_color_picker": {"r": 255, "g": 255, "b": 255, "a": 1},
            "opacity": 80, "num_buckets": 5, "legend_position": "tr", "legend_format": ",d", "row_limit": 100,
            "js_columns": ["zone_label", "density_per_100m2"], "adhoc_filters": [], "time_range": "No filter",
        }),
        # ---------------- ③ 밀집도 heatmap
        ("③ 밀집도 Heatmap (최근 10분)", "v_heat_10m", {
            "viz_type": "deck_heatmap", **base_map,
            "spatial": {"type": "latlong", "lonCol": "lon", "latCol": "lat"},
            "size": sql_metric("SUM(weight)", "체류 인원·초"),
            "intensity": 1, "radius_pixels": 25, "aggregation": "sum",
            "color_scheme_type": "linear_palette", "linear_color_scheme": "fire",
            "row_limit": 10000, "adhoc_filters": [], "time_range": "No filter",
        }),
        # ---------------- ④ 현재 위치
        ("④ 현재 방문객 위치 (최근 15초)", "v_current_positions", {
            "viz_type": "deck_scatter", **base_map,
            "spatial": {"type": "latlong", "lonCol": "lon", "latCol": "lat"},
            "point_radius_fixed": {"type": "fix", "value": "0.8"}, "point_unit": "radius_m",
            "min_radius": 2, "max_radius": 8, "multiplier": 1,
            "color_scheme_type": "categorical_palette", "dimension": "floor_name", "color_scheme": "supersetColors",
            "color_picker": {"r": 0, "g": 200, "b": 255, "a": 1},
            "js_columns": ["visitor_label", "zone_name", "stay_seconds"],
            "row_limit": 5000, "adhoc_filters": [], "time_range": "No filter",
        }),
        # ---------------- ⑤ 실시간 동선
        ("⑤ 실시간 동선 (최근 3분 궤적)", "v_paths_live", {
            "viz_type": "deck_path", **base_map,
            "line_column": "path_json", "line_type": "json", "reverse_long_lat": False,
            "line_width": 2, "line_width_unit": "pixels",
            "color_picker": {"r": 0, "g": 230, "b": 180, "a": 0.55},
            "js_columns": ["visitor_label", "current_floor_name"],
            "row_limit": 300, "adhoc_filters": [], "time_range": "No filter",
        }),
        # ---------------- ⑥ 매장 간 흐름 (Sankey)
        ("⑥ 매장 간 흐름 (입구→1~4차 방문 카테고리, 최근 60분)", "v_category_flow_steps", {
            "viz_type": "sankey_v2",
            "source": "source", "target": "target",
            "metric": sql_metric("SUM(visitors)", "방문객"),
            "row_limit": 1000, "adhoc_filters": [], "time_range": "No filter",
            "color_scheme": "supersetColors",
        }),
        # ---------------- ⑦ 매장 관계 그래프
        ("⑦ 매장 관계 그래프 (매장→매장 이동, 최근 60분)", "v_store_flow_pairs", {
            "viz_type": "graph_chart",
            "source": "source", "target": "target",
            "source_category": "source_floor", "target_category": "target_floor",
            "metric": sql_metric("SUM(moves)", "이동 수"),
            "layout": "force", "edgeSymbol": "none,arrow", "roam": True, "draggable": True,
            "selectedMode": "single", "showSymbolThreshold": 0,
            "repulsion": 900, "gravity": 0.2, "edgeLength": 220, "friction": 0.2,
            "baseNodeSize": 18, "baseEdgeWidth": 2.5,
            "show_legend": True, "legendType": "scroll", "legendOrientation": "top",
            "row_limit": 120, "adhoc_filters": [], "time_range": "No filter",
            "color_scheme": "supersetColors",
        }),
        # ---------------- ⑧ 구역 x 시간 heatmap
        ("⑧ 매장별 시간대 밀집도 (분 단위 평균 인원)", "v_zone_occupancy_1m", {
            "viz_type": "heatmap_v2",
            "x_axis": "time_kst", "time_grain_sqla": "PT1M", "groupby": "zone_label",
            "metric": sql_metric("SUM(avg_occupancy)", "평균 인원"),
            "adhoc_filters": [{"expressionType": "SIMPLE", "subject": "zone_type", "operator": "==",
                               "comparator": "store", "clause": "WHERE",
                               "filterOptionName": "f_" + uuid.uuid4().hex[:10]}, last_60m],
            "time_range": "No filter", "row_limit": 10000,
            "linear_color_scheme": "schemeYlOrRd", "normalize_across": "heatmap",
            "sort_x_axis": "alpha_asc", "sort_y_axis": "alpha_asc",
            "legend_type": "continuous", "xscale_interval": -1, "yscale_interval": -1,
            "left_margin": "auto", "bottom_margin": "auto", "value_bounds": [None, None],
            "y_axis_format": "SMART_NUMBER", "x_axis_time_format": "%H:%M", "show_legend": True,
        }),
        # ---------------- ⑨ 층별 체류 인원 추이
        ("⑨ 층별 체류 인원 추이 (최근 60분)", "v_floor_occupancy_1m", {
            "viz_type": "echarts_area",
            "x_axis": "time_kst", "time_grain_sqla": "PT1M",
            "metrics": [sql_metric("SUM(avg_occupancy)", "평균 체류 인원")],
            "groupby": ["floor_name"], "stack": "Stack", "opacity": 0.6, "markerEnabled": False,
            "time_range": "No filter", "adhoc_filters": [last_60m], "row_limit": 10000,
            "x_axis_time_format": "%H:%M", "y_axis_format": ",d", "rich_tooltip": True,
            "show_legend": True, "legendType": "scroll", "legendOrientation": "top",
            "order_desc": True, "color_scheme": "supersetColors", "truncate_metric": True,
        }),
        # ---------------- 보너스: 매장 연관도 표
        ("매장 동시방문 연관도 (오늘, Lift)", "v_store_affinity", {
            "viz_type": "table", "query_mode": "raw",
            "all_columns": ["store_a", "store_b", "co_visitors", "support", "confidence_a_to_b", "lift"],
            "order_by_cols": [json.dumps(["lift", False])],
            "adhoc_filters": [sql_filter("co_visitors >= 5")],
            "row_limit": 30, "time_range": "No filter", "table_timestamp_format": "smart_date",
            "show_cell_bars": True, "include_search": False,
        }),
    ]
    out = []
    for name, dsname, params in specs:
        params = dict(params)
        params["datasource"] = f"{ds[dsname]}__table"
        out.append((name, dsname, params))
    return out


def ensure_chart(ss, name, ds_id, params, dashboards=None):
    body = {
        "slice_name": name,
        "viz_type": params["viz_type"],
        "datasource_id": ds_id,
        "datasource_type": "table",
        "params": json.dumps(params, ensure_ascii=False),
        "cache_timeout": None,
    }
    if dashboards is not None:
        body["dashboards"] = dashboards
    cid = ss.find("chart", "slice_name", name)
    if cid:
        ss.req("PUT", f"chart/{cid}", json=body)
        print(f"  [chart] updated {cid:4d}  {name}")
    else:
        cid = ss.req("POST", "chart/", json=body)["id"]
        print(f"  [chart] created {cid:4d}  {name}")
    return cid


# --------------------------------------------------------------------------- 4) 대시보드
def build_position(rows, title):
    """rows = [[(chart_id, slice_name, width, height), ...], ...]"""
    pos = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        "GRID_ID": {"type": "GRID", "id": "GRID_ID", "children": [], "parents": ["ROOT_ID"]},
        "HEADER_ID": {"id": "HEADER_ID", "type": "HEADER", "meta": {"text": title}},
    }
    for ri, row in enumerate(rows):
        rid = f"ROW-{ri}"
        pos["GRID_ID"]["children"].append(rid)
        pos[rid] = {"type": "ROW", "id": rid, "children": [], "parents": ["ROOT_ID", "GRID_ID"],
                    "meta": {"background": "BACKGROUND_TRANSPARENT"}}
        for ci, (cid, name, w, h) in enumerate(row):
            key = f"CHART-{ri}-{ci}"
            pos[rid]["children"].append(key)
            pos[key] = {"type": "CHART", "id": key, "children": [], "parents": ["ROOT_ID", "GRID_ID", rid],
                        "meta": {"chartId": cid, "sliceName": name, "width": w, "height": h}}
    return pos


def ensure_dashboard(ss, rows, chart_ids):
    meta = {
        "refresh_frequency": 10,             # 10초 자동 새로고침
        "timed_refresh_immune_slices": [],
        "expanded_slices": {}, "label_colors": {}, "shared_label_colors": [],
        "color_scheme": "supersetColors", "cross_filters_enabled": False,
        "native_filter_configuration": [],
    }
    did = ss.find("dashboard", "slug", DASHBOARD_SLUG)
    body = {"dashboard_title": DASHBOARD_TITLE, "slug": DASHBOARD_SLUG, "published": True,
            "json_metadata": json.dumps(meta, ensure_ascii=False)}
    if not did:
        did = ss.req("POST", "dashboard/", json=body)["id"]
        print(f"  [dashboard] created id={did}")
    # 차트 ↔ 대시보드 연결 후 레이아웃 지정
    for cid in chart_ids:
        ss.req("PUT", f"chart/{cid}", json={"dashboards": [did]})
    body["position_json"] = json.dumps(build_position(rows, DASHBOARD_TITLE), ensure_ascii=False)
    ss.req("PUT", f"dashboard/{did}", json=body)
    print(f"  [dashboard] layout updated id={did}")
    return did


def main():
    load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=env("SUPERSET_URL", "http://127.0.0.1:8088"))
    ap.add_argument("--user", default=env("SUPERSET_USER", "admin"))
    ap.add_argument("--password", default=env("SUPERSET_PASSWORD", "admin"))
    ap.add_argument("--ch-host", default=env("SUPERSET_CH_HOST", "127.0.0.1"))
    ap.add_argument("--ch-port", default=env("CH_HTTP_PORT", "8123"))
    ap.add_argument("--ro-user", default=env("RO_USER", "mall_ro"))
    ap.add_argument("--ro-password", default=env("RO_PASSWORD", ""))
    ap.add_argument("--map-style", default=OSM_MAP,
                    help="deck.gl 배경지도. 예: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png'")
    a = ap.parse_args()

    print(f"Superset: {a.url}")
    ss = Superset(a.url, a.user, a.password)
    db_id = ensure_database(ss, a)
    ds = ensure_datasets(ss, db_id)

    ids = {}
    for name, dsname, params in chart_specs(ds, a.map_style):
        ids[name] = ensure_chart(ss, name, ds[dsname], params)

    # 오버레이(멀티 레이어): 도면 + 혼잡도 + 동선 + 현재 위치
    overlay_name = "★ 실시간 관제 맵 (도면·혼잡도·동선·현재 위치)"
    overlay = {
        "viz_type": "deck_multi", "mapbox_style": a.map_style, "viewport": VIEWPORT_WIDE, "autozoom": False,
        "deck_slices": [ids["① 건물 도면 (3개 층)"], ids["② 도면 혼잡도 (구역별 현재 인원)"],
                        ids["⑤ 실시간 동선 (최근 3분 궤적)"], ids["④ 현재 방문객 위치 (최근 15초)"]],
        "datasource": f"{ds['v_zones']}__table", "adhoc_filters": [], "time_range": "No filter",
    }
    ids[overlay_name] = ensure_chart(ss, overlay_name, ds["v_zones"], overlay)

    n = lambda k: (ids[k], k)  # noqa: E731
    rows = [
        [(*n("KPI · 현재 체류 인원"), 3, 22), (*n("KPI · 오늘 누적 방문객"), 3, 22),
         (*n("KPI · 평균 체류시간(분)"), 3, 22), (*n("KPI · 1인당 방문 매장 수"), 3, 22)],
        [(*n(overlay_name), 12, 75)],
        [(*n("② 도면 혼잡도 (구역별 현재 인원)"), 6, 55), (*n("③ 밀집도 Heatmap (최근 10분)"), 6, 55)],
        [(*n("④ 현재 방문객 위치 (최근 15초)"), 6, 55), (*n("⑤ 실시간 동선 (최근 3분 궤적)"), 6, 55)],
        [(*n("⑨ 층별 체류 인원 추이 (최근 60분)"), 5, 70), (*n("⑧ 매장별 시간대 밀집도 (분 단위 평균 인원)"), 7, 70)],
        [(*n("⑥ 매장 간 흐름 (입구→1~4차 방문 카테고리, 최근 60분)"), 6, 90), (*n("⑦ 매장 관계 그래프 (매장→매장 이동, 최근 60분)"), 6, 90)],
        [(*n("매장 동시방문 연관도 (오늘, Lift)"), 6, 60), (*n("① 건물 도면 (3개 층)"), 6, 60)],
    ]
    did = ensure_dashboard(ss, rows, list(ids.values()))
    print(f"\n완료 → {a.url}/superset/dashboard/{DASHBOARD_SLUG}/  (id={did})")


if __name__ == "__main__":
    main()
