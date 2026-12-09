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
    else:
        with st.spinner("周辺の競合院を検索しています..."):
            df_all, places_err = fetch_competitors_1000m(geo["lat"], geo["lng"], api_key)

        if places_err:
            st.error(f"競合検索エラー（Places API New）: {places_err}")
            st.stop()
        else:
            if not df_all.empty:
                only_direct = False
                base_df = df_all[df_all["is_direct"]] if only_direct else df_all
                radius = 1000
                df_filtered = base_df[base_df["距離(m)"] <= radius].sort_values("距離(m)").copy()
            else:
                base_df = pd.DataFrame()
                df_filtered = pd.DataFrame()

            comp_count = len(df_filtered)
            # オープンデータ自動読込枠（次のステップでファイルを置くと自動点灯）
            total_pop, day_pop = None, None
            try:
                _mp = pd.read_parquet("data/mesh_pop.parquet") if os.path.exists("data/mesh_pop.parquet") else None
            except Exception:
                _mp = None

            if os.path.exists("data/mesh_pop.parquet"):
                try:
                    mp_df = pd.read_parquet("data/mesh_pop.parquet")
                except Exception:
                    mp_df = pd.DataFrame(columns=["lat", "lng", "population"])
                dlat = radius / 111000.0 + 0.01
                dlng = radius / 91000.0 + 0.01
                if not mp_df.empty:
                    sub = mp_df[(mp_df["lat"].between(geo["lat"] - dlat, geo["lat"] + dlat)) & (mp_df["lng"].between(geo["lng"] - dlng, geo["lng"] + dlng))].copy()
                else:
                    sub = pd.DataFrame()
        if not sub.empty:
            sub["dist"] = sub.apply(lambda r: calc_distance_m(geo["lat"], geo["lng"], r["lat"], r["lng"]), axis=1)
            total_pop = int(sub[sub["dist"] <= radius]["population"].sum())
            avg_income = "次ステップで連携"
            station_info = "次ステップで連携"

            import csv, glob
            for _inc_f in [f for f in glob.glob("data/FEH_00200502*.csv") if f not in ("data/FEH_00200521_261201180708.csv", "data/stations.csv")]:
                _inc_map = {}
                with open(_inc_f, "r", encoding="cp932", errors="ignore") as _f:
                    for _r in csv.reader(_f):
                        if len(_r) >= 8:
                            _nm = _r[5].strip()
                            _v = _r[7].replace(",", "").strip()
                            try:
                                _fv = float(_v)
                                if _nm: _inc_map[_nm] = _fv
                            except ValueError:
                                pass
                if _inc_map:
                    _target = (geo.get("muni_tax", "") + geo.get("muni", "") + geo.get("formatted", "")).replace(" ", "").replace("\u3000", "")
                    _cands = [k for k in _inc_map.keys() if k.replace(" ", "").replace("\u3000", "") in _target]
                    _cands.sort(key=len, reverse=True)
                    if _cands:
                        avg_income = f"{_inc_map[_cands[0]] / 10:,.1f} 万円"
                        break
            if os.path.exists("data/ward_income.csv"):
                with open("data/ward_income.csv", "r", encoding="utf-8-sig") as _wf:
                    _wmap = {r[0].strip(): float(r[1]) for r in csv.reader(_wf) if len(r) >= 2 and r[1].replace(".", "", 1).isdigit()}
                _wt = (geo.get("muni", "") + geo.get("formatted", "")).replace(" ", "").replace("\u3000", "")
                _wc = [k for k in _wmap.keys() if k.replace(" ", "") in _wt]
                _wc.sort(key=len, reverse=True)
                if _wc:
                    avg_income = f"{_wmap[_wc[0]]:,.1f} 万円"
                    geo["muni_tax"] = __import__("re").sub(r"^(北海道|東京都|京都府|大阪府|.{2,3}県)", "", _wc[0])
            if os.path.exists("data/stations.csv"):
                st_df = pd.read_csv("data/stations.csv")
                st_df["dist"] = st_df.apply(lambda r: calc_distance_m(geo["lat"], geo["lng"], r["lat"], r["lng"]), axis=1)
                nearest = st_df.sort_values("dist").iloc[0]
                station_info = f"{nearest['駅名']}駅：{int(nearest['乗降客数']):,} 人/日（{int(nearest['dist'])}m）"

    day_ratio = None
    if total_pop is not None and os.path.exists("data/FEH_00200521_261201180708.csv"):
        import csv
        _n100, _d180 = {}, {}
        with open("data/FEH_00200521_261201180708.csv", "r", encoding="cp932", errors="ignore") as _f:
            for _r in csv.reader(_f):
                if len(_r) >= 11 and _r[3].strip() in ("100", "180"):
                    _nm = _r[8].strip()
                    _v = _r[10].replace(",", "").strip()
                    if _nm and _v.isdigit():
                        if _r[3].strip() == "100": _n100[_nm] = int(_v)
                        else: _d180[_nm] = int(_v)
        _target = (geo.get("muni", "") + geo.get("formatted", "")).replace(" ", "")
        _cands = [k for k in _n100.keys() if k and k.replace(" ", "") in _target]
        _cands.sort(key=len, reverse=True)
        for _k in _cands:
            if _k in _d180 and _n100[_k] > 0:
              day_ratio = _a150[_K] / _n150[_K]
            day_pop = int(round(total_pop * day_ratio))
            break

            st.subheader(f"📍 {geo['formatted']} ({geo['muni']} / 半径{radius}m) ")

            # KPIカード表示
            comb_pop = (total_pop + day_pop) if (total_pop is not None and day_pop is not None) else None
            c1, c2, c3, c4, c5_top = st.columns(5)
            c1.metric("競合数", f"{comp_count} 院", "直接競合のみ" if only_direct else "整体等を含む")
            c2.metric("夜間人口", f"{total_pop:,} 人" if total_pop is not None else "次ステップで連携")
            c3.metric("昼間人口", f"{day_pop:,} 人 ({day_ratio*100:.1f}%)" if (day_pop is not None and day_ratio) else "次ステップで連携")
            c4.metric("総人口（夜間+昼間）", f"{comb_pop:,} 人" if comb_pop is not None else "次ステップで連携")
            c5_top.metric("総人口/競合数", f"{int(comb_pop / comp_count):,} 人/院" if (comb_pop is not None and comp_count > 0) else "次ステップで自動計算")

            c5, c6 = st.columns(2)
            avg_income = locals().get("avg_income", "次ステップで連携")
            station_info = locals().get("station_info", "次ステップで連携")
            c5.metric(f"平均所得 ({geo['muni_tax']}) ", avg_income)
            c6.metric("最寄り駅の乗降客数", station_info)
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
                data=[{"lat": geo["lat"], "lng": geo["lng"]}],
                get_position="[lng, lat]",
                get_radius=18,
                get_fill_color=[37, 99, 235, 255],
            ),
        ]
        if not df_filtered.empty:
            if {"lat", "lng"}.issubset(df_filtered.columns):
                layers.append(pdk.Layer("ScatterplotLayer", data=df_filtered, get_position="[lng, lat]", get_radius=14, get_fill_color=[220, 38, 38, 220], pickable=True))
        _zoom = 15.2 if radius <= 500 else (14.7 if radius <= 700 else 14.2)
        st.pydeck_chart(pdk.Deck(map_style="https://basemaps.cartocdn.com/gl/voyager-gl-style/style.json", initial_view_state=pdk.ViewState(latitude=geo["lat"], longitude=geo["lng"], zoom=_zoom, pitch=0), layers=layers, tooltip={"text": "{??}\n{??}?{??(m)}m?"}), use_container_width=True)
    with col_table:
        if not df_filtered.empty:
            show_df = df_filtered[["院名", "区分", "距離(m)", "評価", "口コミ数", "住所"]]
            st.dataframe(show_df, use_container_width=True, hide_index=True, height=340)
            csv_bytes = show_df.to_csv(index=False).encode('utf-8-sig')
            _seq = globals().get('_dl_seq', 0) + 1
            globals()['_dl_seq'] = _seq
            st.download_button(
                '📥 競合リストをCSV出力',
                data=csv_bytes,
                file_name=f"競合一覧_{geo.get('muni', '')}_{radius}m.csv",
                mime='text/csv',
                key=f'dl_btn_{radius}_{_seq}'
            )
        else:
            st.info('該当範囲に競合院は見つかりませんでした。')

    # 500m / 700m / 1000m 横並び比較表
    st.divider()
    st.markdown("#### 📊 商圏範囲別（500m・700m・1000m）比較サマリー")
    summary_rows = []
    for r_val in [500, 700, 1000]:
        c_val = len(base_df[base_df["距離(m)"] <= r_val]) if not base_df.empty else 0
        p_val = None
        if os.path.exists("data/mesh_pop.parquet"):
            _mp = pd.read_parquet("data/mesh_pop.parquet")
            _dlat = r_val / 111000.0 + 0.01
            _dlng = r_val / 91000.0 + 0.01
            _sub = _mp[(_mp["lat"].between(geo["lat"] - _dlat, geo["lat"] + _dlat)) & (_mp["lng"].between(geo["lng"] - _dlng, geo["lng"] + _dlng))].copy()
            if not _sub.empty:
                _sub["dist"] = _sub.apply(lambda r: calc_distance_m(geo["lat"], geo["lng"], r["lat"], r["lng"]), axis=1)
                p_val = int(_sub[_sub["dist"] <= r_val]["population"].sum())
        _d_val = int(round(p_val * day_ratio)) if (p_val is not None and day_ratio) else None
        _t_val = (p_val + _d_val) if (p_val is not None and _d_val is not None) else None
        summary_rows.append({
            "商圏範囲": f"半径 {r_val}m",
            "競合数": f"{c_val} 院",
            "夜間人口": f"{p_val:,} 人" if p_val is not None else "次ステップで連携",
            "昼間人口": f"{_d_val:,} 人 ({day_ratio*100:.1f}%)" if (_d_val is not None and day_ratio) else "次ステップで連携",
            "総人口（夜間＋昼間）": f"{_t_val:,} 人" if _t_val is not None else "次ステップで連携",
            "総人口（夜間＋昼間）／競合数": f"{int(_t_val / c_val):,} 人/院" if (_t_val is not None and c_val > 0) else "次ステップで自動計算",
            "市区町村平均所得": avg_income,
            "最寄り駅乗降客数": station_info,
        })
    st.table(pd.DataFrame(summary_rows))
    import store_compare
    store_compare.render_comparison(geo, summary_rows, api_key, calc_distance_m, geocode_address, fetch_competitors_1000m)
else:
    st.info("👈 左側のメニューに「Google Maps APIキー」と「候補地住所」を入力して「商圏データを取得」を押してください。")
