import csv
import glob
import os

import pandas as pd
import pydeck as pdk
import requests
import streamlit as st

try:
    import store_compare
except Exception:
    store_compare = None


st.set_page_config(page_title="鍼灸接骨院 商圏データ分析アプリ", layout="wide")


def geocode_address(address: str, api_key: str):
    url = "https://maps.googleapis.com/maps/api/geocode/json"
    params = {"address": address, "key": api_key, "language": "ja"}
    try:
        res = requests.get(url, params=params, timeout=15)
        res.raise_for_status()
        data = res.json()
    except Exception as e:
        return None, str(e)

    if data.get("status") != "OK" or not data.get("results"):
        return None, data.get("error_message") or data.get("status") or "住所を特定できませんでした"

    top = data["results"][0]
    loc = top["geometry"]["location"]
    pref = ""
    city = ""
    ward = ""
    for comp in top.get("address_components", []):
        types = comp.get("types", [])
        if "administrative_area_level_1" in types:
            pref = comp.get("long_name", "")
        elif "locality" in types:
            city = comp.get("long_name", "")
        elif "sublocality_level_1" in types or "ward" in types:
            ward = comp.get("long_name", "")

    muni = f"{pref}{city}{ward}" if (pref or city or ward) else "市区町村不明"
    muni_tax = f"{pref}{city}" if (pref or city) else muni
    return {
        "lat": loc["lat"],
        "lng": loc["lng"],
        "formatted": top.get("formatted_address", address),
        "muni": muni,
        "muni_tax": muni_tax,
    }, None


def fetch_competitors_1000m(lat: float, lng: float, api_key: str):
    url = "https://places.googleapis.com/v1/places:searchNearby"
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": "places.displayName,places.formattedAddress,places.location,places.types",
    }
    payload = {
"includedTypes": ["physiotherapist", "chiropractor", "spa"],
        "maxResultCount": 20,
        "languageCode": "ja",
        "locationRestriction": {
            "circle": {
                "center": {"latitude": lat, "longitude": lng},
                "radius": 1000.0,
            }
        },
    }
  try:
        res = requests.post(url, headers=headers, json=payload, timeout=20)
        if not res.ok:
            return pd.DataFrame(), f"{res.status_code} {res.reason}: {res.text}"
        res.raise_for_status()
        data = res.json()
    except Exception as e:
        return pd.DataFrame(), str(e)

    rows = []
    for p in data.get("places", []):
        p_loc = p.get("location", {})
        p_lat = p_loc.get("latitude")
        p_lng = p_loc.get("longitude")
        if p_lat is None or p_lng is None:
            continue
        dist_m = int(round(calc_distance_m(lat, lng, p_lat, p_lng)))
        types = p.get("types", [])
        is_direct = any(t in types for t in ["physiotherapist", "chiropractor"])
        rows.append(
            {
                "名称": p.get("displayName", {}).get("text", "名称不明"),
                "住所": p.get("formattedAddress", ""),
                "距離(m)": dist_m,
                "lat": p_lat,
                "lng": p_lng,
                "is_direct": is_direct,
            }
        )

    if not rows:
        return pd.DataFrame(columns=["名称", "住所", "距離(m)", "lat", "lng", "is_direct"]), None
    return pd.DataFrame(rows), None


def calc_distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    from math import asin, cos, radians, sin, sqrt

    r = 6371000.0
    dlat = radians(lat2 - lat1)
    dlng = radians(lng2 - lng1)
    a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlng / 2) ** 2
    return 2 * r * asin(sqrt(a))


st.title("📍 鍼灸接骨院 商圏データ分析アプリ")

with st.sidebar:
    st.header("検索設定")
    default_key = st.secrets.get("GOOGLE_MAPS_API_KEY", "") if hasattr(st, "secrets") else ""
    api_key = st.text_input("Google Maps APIキー", value=default_key, type="password")
    address_input = st.text_input("候補地住所", value=st.session_state.get("target_address", "大阪市港区弁天1-2-1"))
    if st.button("商圏データを取得"):
        st.session_state["target_address"] = address_input.strip()

if "target_address" in st.session_state and st.session_state["target_address"] and api_key:
    with st.spinner("データを取得・集計しています..."):
        geo, geo_err = geocode_address(st.session_state["target_address"], api_key)

    if geo_err:
        st.error(f"住所変換エラー（Geocoding API）: {geo_err}")
        st.stop()

    with st.spinner("周辺の競合院を検索しています..."):
        df_all, places_err = fetch_competitors_1000m(geo["lat"], geo["lng"], api_key)

    if places_err:
        st.error(f"競合検索エラー（Places API New）: {places_err}")
        st.stop()

    only_direct = False
    radius = 1000

    if not df_all.empty:
        base_df = df_all[df_all["is_direct"]] if only_direct else df_all
        df_filtered = base_df[base_df["距離(m)"] <= radius].sort_values("距離(m)").copy()
    else:
        base_df = pd.DataFrame(columns=["名称", "住所", "距離(m)", "lat", "lng", "is_direct"])
        df_filtered = pd.DataFrame(columns=["名称", "住所", "距離(m)", "lat", "lng", "is_direct"])

    comp_count = len(df_filtered)

    total_pop = None
    day_pop = None
    day_ratio = None
    avg_income = "次ステップで連携"
    station_info = "次ステップで連携"

    mp_df = pd.DataFrame(columns=["lat", "lng", "population"])
    if os.path.exists("data/mesh_pop.parquet"):
        try:
            loaded_mp = pd.read_parquet("data/mesh_pop.parquet")
            if isinstance(loaded_mp, pd.DataFrame) and not loaded_mp.empty:
                mp_df = loaded_mp
        except Exception:
            mp_df = pd.DataFrame(columns=["lat", "lng", "population"])

    if not mp_df.empty and {"lat", "lng", "population"}.issubset(mp_df.columns):
        dlat = radius / 111000.0 + 0.01
        dlng = radius / 91000.0 + 0.01
        sub = mp_df[
            mp_df["lat"].between(geo["lat"] - dlat, geo["lat"] + dlat)
            & mp_df["lng"].between(geo["lng"] - dlng, geo["lng"] + dlng)
        ].copy()
        if not sub.empty:
            sub["dist"] = sub.apply(
                lambda r: calc_distance_m(geo["lat"], geo["lng"], r["lat"], r["lng"]),
                axis=1,
            )
            total_pop = int(sub[sub["dist"] <= radius]["population"].sum())

    muni_label = geo.get("muni") or "市区町村不明"
    muni_tax_label = geo.get("muni_tax") or muni_label

    st.subheader(f"📍 {geo['formatted']} ({muni_label} / 半径{radius}m)")

    comb_pop = (total_pop + day_pop) if (total_pop is not None and day_pop is not None) else None
    c1, c2, c3, c4, c5_top = st.columns(5)
    c1.metric("競合数", f"{comp_count} 院", "直接競合のみ" if only_direct else "整体等を含む")
    c2.metric("夜間人口", f"{total_pop:,} 人" if total_pop is not None else "次ステップで連携")
    c3.metric(
        "昼間人口",
        f"{day_pop:,} 人 ({day_ratio*100:.1f}%)" if (day_pop is not None and day_ratio) else "次ステップで連携",
    )
    c4.metric("総人口（夜間+昼間）", f"{comb_pop:,} 人" if comb_pop is not None else "次ステップで連携")
    c5_top.metric(
        "総人口/競合数",
        f"{int(comb_pop / comp_count):,} 人/院" if (comb_pop is not None and comp_count > 0) else "次ステップで自動計算",
    )

    c5, c6 = st.columns(2)
    c5.metric(f"平均所得 ({muni_tax_label})", avg_income)
    c6.metric("最寄り駅の乗降客数", station_info)

    col_map, col_table = st.columns([1.1, 1])
    with col_map:
        layers = [
            pdk.Layer(
                "ScatterplotLayer",
                data=[{"lat": geo["lat"], "lng": geo["lng"]}],
                get_position="[lng, lat]",
                get_radius=radius,
                get_fill_color=[37, 99, 235, 35],
                get_line_color=[37, 99, 235, 220],
                stroked=True,
                line_width_min_pixels=2,
            ),
            pdk.Layer(
                "ScatterplotLayer",
                data=[{"lat": geo["lat"], "lng": geo["lng"], "name": "候補地"}],
                get_position="[lng, lat]",
                get_radius=45,
                get_fill_color=[220, 38, 38, 220],
                pickable=True,
            ),
        ]
        if not df_filtered.empty and {"lat", "lng"}.issubset(df_filtered.columns):
            layers.append(
                pdk.Layer(
                    "ScatterplotLayer",
                    data=df_filtered.to_dict("records"),
                    get_position="[lng, lat]",
                    get_radius=35,
                    get_fill_color=[16, 185, 129, 210],
                    pickable=True,
                )
            )

        view_state = pdk.ViewState(
            latitude=geo["lat"],
            longitude=geo["lng"],
            zoom=13.5,
            pitch=0,
        )
        st.pydeck_chart(pdk.Deck(layers=layers, initial_view_state=view_state, tooltip={"text": "{名称}\n{住所}"}))

    with col_table:
        st.markdown("#### 周辺競合一覧（半径1,000m）")
        if not df_filtered.empty:
            show_cols = [c for c in ["名称", "住所", "距離(m)"] if c in df_filtered.columns]
            st.dataframe(df_filtered[show_cols], use_container_width=True, hide_index=True)
        else:
            st.info("半径1,000m以内の競合データはありません。")

    summary_rows = [
        {"項目": "候補地", "値": geo.get("formatted", st.session_state["target_address"])},
        {"項目": "半径", "値": f"{radius} m"},
        {"項目": "競合数", "値": f"{comp_count} 院"},
        {"項目": "夜間人口", "値": f"{total_pop:,} 人" if total_pop is not None else "次ステップで連携"},
        {"項目": "昼間人口", "値": f"{day_pop:,} 人" if day_pop is not None else "次ステップで連携"},
        {"項目": "平均所得", "値": avg_income},
        {"項目": "最寄り駅の乗降客数", "値": station_info},
    ]

    if store_compare is not None and hasattr(store_compare, "render_comparison"):
        try:
            store_compare.render_comparison(
                geo,
                summary_rows,
                api_key,
                calc_distance_m,
                geocode_address,
                fetch_competitors_1000m,
            )
        except Exception as e:
            st.warning(f"店舗比較セクションの表示をスキップしました: {e}")
