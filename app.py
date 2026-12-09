import math
import os
import requests
import pandas as pd
import pydeck as pdk
import streamlit as st

st.set_page_config(page_title="商圏分析アプリ（鍼灸接骨院）", layout="wide")
st.title("📍 鍼灸接骨院 商圏データ分析アプリ")

# --- ユーティリティ関数 ---
def calc_distance_m(lat1, lon1, lat2, lon2):
    """2点間の直線距離（メートル）を計算"""
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return int(r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a)))

@st.cache_data(show_spinner=False)
def geocode_address(address, api_key):
    """住所から緯度・経度・市区町村名を取得"""
    url = "https://maps.googleapis.com/maps/api/geocode/json"
    res = requests.get(url, params={"address": address, "language": "ja", "key": api_key.strip()}).json()
    if res.get("status") != "OK":
        err_msg = res.get("error_message", "住所またはAPIキーの設定をご確認ください。")
        return None, f"{res.get('status')}: {err_msg}"

    result = res["results"][0]
    loc = result["geometry"]["location"]
    pref, city, ward = "", "", ""
    for comp in result["address_components"]:
        types = comp["types"]
        if "administrative_area_level_1" in types:
            pref = comp["long_name"]
        elif "locality" in types:
            city = comp["long_name"]
        elif ("ward" in types or "sublocality_level_1" in types) and comp["long_name"].endswith("区"):
            ward = comp["long_name"]

    muni_display = f"{pref}{city}{ward}" if city.endswith("市") else f"{pref}{city}"
    muni_tax = f"{pref}{city}"  # 市区町村単位（平均所得マッチング用）
    return {
        "lat": loc["lat"],
        "lng": loc["lng"],
        "muni": muni_display,
        "muni_tax": muni_tax,
        "formatted": result["formatted_address"],
    }, None

@st.cache_data(show_spinner=False)
def fetch_competitors_1000m(lat, lng, api_key):
    """半径1000m圏内の競合院を一括取得し、重複を除外して返す"""
    url = "https://places.googleapis.com/v1/places:searchText"
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key.strip(),
        "X-Goog-FieldMask": "places.id,places.displayName,places.location,places.rating,places.userRatingCount,places.formattedAddress",
    }
    direct_keywords = ["接骨", "整骨", "鍼灸", "はり", "きゅう", "しんきゅう", "鍼", "灸"]
    places_dict = {}

    for query in ["整骨院 接骨院", "鍼灸院", "整体院"]:
        body = {
            "textQuery": query,
            "languageCode": "ja",
            "maxResultCount": 20,
            "locationBias": {"circle": {"center": {"latitude": lat, "longitude": lng}, "radius": 1000.0}},
        }
        res = requests.post(url, headers=headers, json=body).json()
        if "error" in res:
            return None, res["error"].get("message", "Places API (New) の有効化をご確認ください。")

        for p in res.get("places", []):
            pid = p["id"]
            if pid in places_dict:
                continue
            plat, plng = p["location"]["latitude"], p["location"]["longitude"]
            dist = calc_distance_m(lat, lng, plat, plng)
            if dist <= 1000:
                name = p.get("displayName", {}).get("text", "名称不明")
                is_direct = any(k in name for k in direct_keywords)
                places_dict[pid] = {
                    "院名": name,
                    "区分": "直接競合（接骨・鍼灸）" if is_direct else "周辺競合（整体等）",
                    "is_direct": is_direct,
                    "距離(m)": dist,
                    "評価": p.get("rating", None),
                    "口コミ数": p.get("userRatingCount", 0),
                    "住所": p.get("formattedAddress", ""),
                    "lat": plat,
                    "lng": plng,
                }
    return pd.DataFrame(list(places_dict.values())), None

# --- サイドバー設定 ---
with st.sidebar:
    st.header("⚙️ 検索設定")
    with st.form("search_form"):
        _sec_key = ""
        try:
            if "GOOGLE_MAPS_API_KEY" in st.secrets:
                _sec_key = str(st.secrets["GOOGLE_MAPS_API_KEY"]).strip()
        except Exception:
            pass
        if not _sec_key:
            _sec_key = os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()
        if _sec_key:
            api_key = _sec_key
            st.caption("🔑 APIキー: サーバー設定から読み込み済み")
        else:
            api_key_in = st.text_input("Google Maps APIキー ", value=st.session_state.get("api_key", ""), type="password")
            if api_key_in.strip():
                st.session_state["api_key"] = api_key_in.strip()
            api_key = st.session_state.get("api_key", "")
            addr_in = st.text_input(
                "候補地住所",
                value=st.session_state.get("target_address", ""),
                placeholder="例：大阪府大阪市天王寺区...",
            )
            submitted = st.form_submit_button("商圏データを取得")
            if submitted and addr_in.strip():
                st.session_state["target_address"] = addr_in.strip()
if "target_address" in st.session_state and api_key:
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

    # オープンデータ自動読込枠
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

    # KPIカード表示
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

    # 地図 & 競合一覧テーブル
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

    # 店舗比較セクション
    summary_rows = [
        {
            "項目": "候補地",
            "値": geo.get("formatted", st.session_state["target_address"]),
        },
        {
            "項目": "半径",
            "値": f"{radius} m",
        },
        {
            "項目": "競合数",
            "値": f"{comp_count} 院",
        },
        {
            "項目": "夜間人口",
            "値": f"{total_pop:,} 人" if total_pop is not None else "次ステップで連携",
        },
        {
            "項目": "昼間人口",
            "値": f"{day_pop:,} 人" if day_pop is not None else "次ステップで連携",
        },
        {
            "項目": "平均所得",
            "値": avg_income,
        },
        {
            "項目": "最寄り駅の乗降客数",
            "値": station_info,
        },
    ]

    if "store_compare" in globals() and hasattr(store_compare, "render_comparison"):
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
