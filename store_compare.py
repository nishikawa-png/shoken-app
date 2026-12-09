import os, re, csv, io, math, time, urllib.request
import pandas as pd
import streamlit as st

SHEET_CSV_URL = "https://docs.google.com/spreadsheets/d/1B5om_NZZO3wEw-Y3xpFnKBxs9rAXCLW77lqSpm1WtLk/export?format=csv&gid=0"
CACHE_PATH = "data/existing_stores.csv"

def _to_num(s):
    s = str(s).replace(",", "").replace("¥", "").replace("￥", "").strip()
    try:
        v = float(s)
        return v if v > 0 else None
    except ValueError:
        return None

@st.cache_data(ttl=300)
def load_sheet_sales():
    txt = urllib.request.urlopen(SHEET_CSV_URL, timeout=15).read().decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(txt)))
    stores = []
    for r in rows[1:]:
        if len(r) < 2 or not r[0].strip():
            continue
        name = r[0].strip()
        addr = r[1].strip()
        vals = [v for v in (_to_num(c) for c in r[2:]) if v is not None]
        if len(vals) >= 12:
            avg_sales = sum(vals[-12:]) / 12.0
            note = "直近12ヶ月"
        elif len(vals) > 2:
            used = vals[2:]
            avg_sales = sum(used) / len(used)
            note = f"初2ヶ月除({len(used)}ヶ月)"
        else:
            avg_sales = None
            note = f"データ不足({len(vals)}ヶ月)"
        stores.append({
            "院名": name,
            "住所": addr,
            "平均売上_円": avg_sales,
            "売上集計": note,
            "データ月数": len(vals),
        })
    return pd.DataFrame(stores)

def _load_ward_income_map():
    m = {}
    if os.path.exists("data/ward_income.csv"):
        with open("data/ward_income.csv", encoding="utf-8-sig") as f:
            for r in csv.reader(f):
                if len(r) >= 2:
                    try:
                        m[r[0].strip()] = float(r[1])
                    except ValueError:
                        pass
    return m

def _load_day_ratio_map():
    m = {}
    p = "data/FEH_00200521_261201180708.csv"
    if not os.path.exists(p):
        return m
    night_by_nm, day_by_nm = {}, {}
    with open(p, encoding="cp932", errors="ignore") as f:
        for r in csv.reader(f):
            if len(r) < 11:
                continue
            code = r[3].strip()
            nm = r[8].replace(" ", "").replace("\u3000", "")
            val_s = r[10].replace(",", "").strip()
            if not nm or not val_s.isdigit():
                continue
            val = float(val_s)
            if code == "100":
                night_by_nm[nm] = val
            elif code == "180":
                day_by_nm[nm] = val
    for nm, n_val in night_by_nm.items():
        if n_val > 0 and nm in day_by_nm:
            m[nm] = day_by_nm[nm] / n_val
    return m
def _parse_int(s):
    m = re.search(r"([\d,]+)", str(s))
    return int(m.group(1).replace(",", "")) if m else None

def _parse_float(s):
    m = re.search(r"([\d,.]+)", str(s))
    return float(m.group(1).replace(",", "")) if m else None

def _sync_existing_stores(sales_df, api_key, calc_distance_m, geocode_address, fetch_competitors_1000m):
    existing = pd.read_csv(CACHE_PATH, encoding="utf-8-sig") if os.path.exists(CACHE_PATH) else pd.DataFrame()
    done = set(existing["院名"].tolist()) if not existing.empty and "院名" in existing.columns else set()
    todo = sales_df[~sales_df["院名"].isin(done)].copy()
    if todo.empty:
        return existing

    mp = pd.read_parquet("data/mesh_pop.parquet") if os.path.exists("data/mesh_pop.parquet") else pd.DataFrame()
    st_df = pd.read_csv("data/stations.csv", encoding="utf-8-sig") if os.path.exists("data/stations.csv") else pd.DataFrame()
    wmap = _load_ward_income_map()
    dmap = _load_day_ratio_map()

    prog = st.progress(0, text=f"既存院の商圏データを取得中... (0/{len(todo)})")
    new_rows = []
    for idx, (_, row) in enumerate(todo.iterrows(), 1):
        name, addr = row["院名"], row["住所"]
        prog.progress(idx / len(todo), text=f"取得中 ({idx}/{len(todo)}): {name}")
        if not addr:
            continue
        geo, err = geocode_address(addr, api_key)
        if err or not geo:
            continue
        lat, lng = geo["lat"], geo["lng"]

        night_pop = None
        if not mp.empty:
            sub = mp[mp["lat"].between(lat - 0.017, lat + 0.017) & mp["lng"].between(lng - 0.018, lng + 0.018)].copy()
            if not sub.empty:
                sub["dist"] = sub.apply(lambda r: calc_distance_m(lat, lng, r["lat"], r["lng"]), axis=1)
                night_pop = int(sub[sub["dist"] <= 700]["population"].sum())

        target_nm = (geo.get("muni", "") + geo.get("formatted", "") + addr).replace(" ", "").replace("\u3000", "")
        dcands = [k for k in dmap.keys() if k in target_nm]
        dcands.sort(key=len, reverse=True)
        day_ratio = dmap[dcands[0]] if dcands else 1.0
        day_pop = int(round(night_pop * day_ratio)) if night_pop is not None else None

        wcands = [k for k in wmap.keys() if k in target_nm]
        wcands.sort(key=len, reverse=True)
        income = wmap[wcands[0]] if wcands else None

        st_name, st_pass = "", None
        if not st_df.empty:
            sub_s = st_df[st_df["lat"].between(lat - 0.03, lat + 0.03) & st_df["lng"].between(lng - 0.03, lng + 0.03)].copy()
            if not sub_s.empty:
                sub_s["dist"] = sub_s.apply(lambda r: calc_distance_m(lat, lng, r["lat"], r["lng"]), axis=1)
                sub_s = sub_s.sort_values("dist")
                min_d = float(sub_s.iloc[0]["dist"])
                near_pool = sub_s[sub_s["dist"] <= min_d + 150.0].copy()
                p_col = "passengers" if "passengers" in near_pool.columns else "乗降客数"
                n_col = "station_name" if "station_name" in near_pool.columns else "駅名"
                near_pool["_p"] = pd.to_numeric(near_pool[p_col], errors="coerce").fillna(0)
                near = near_pool.sort_values(["_p", "dist"], ascending=[False, True]).iloc[0]
                st_name = str(near.get(n_col, ""))
                st_pass = int(near["_p"])

        comp_700 = None
        try:
            df_c, _ = fetch_competitors_1000m(lat, lng, api_key)
            if df_c is not None and not df_c.empty:
                c7 = df_c[df_c["距離(m)"] <= 700] if "距離(m)" in df_c.columns else df_c
                if "区分" in c7.columns:
                    c7 = c7[c7["区分"].astype(str).str.contains("直接")]
                comp_700 = int(len(c7))
            else:
                comp_700 = 0
        except Exception:
            comp_700 = None

        new_rows.append({
            "院名": name, "住所": addr, "lat": lat, "lng": lng,
            "夜間人口_700m": night_pop, "昼間人口_700m": day_pop,
            "競合数_700m": comp_700, "平均所得_万円": income,
            "最寄り駅": st_name, "駅乗降客数": st_pass,
        })
        time.sleep(0.05)

    prog.empty()
    if new_rows:
        out_df = pd.concat([existing, pd.DataFrame(new_rows)], ignore_index=True) if not existing.empty else pd.DataFrame(new_rows)
        out_df.to_csv(CACHE_PATH, index=False, encoding="utf-8-sig")
        return out_df
    return existing

def render_comparison(geo, summary_rows, api_key, calc_distance_m, geocode_address, fetch_competitors_1000m):
    st.markdown("---")
    st.markdown("#### 🏥 類似既存院との商圏・売上比較（半径700m基準）")

    try:
        sales_df = load_sheet_sales()
    except Exception as e:
        st.error(f"スプレッドシートの読み込みに失敗しました: {e}")
        return

    cached_df = pd.read_csv(CACHE_PATH, encoding="utf-8-sig") if os.path.exists(CACHE_PATH) else pd.DataFrame()
    done_cnt = len(cached_df) if not cached_df.empty else 0
    total_cnt = len(sales_df)
    missing_cnt = max(0, total_cnt - done_cnt)

    c1, c2 = st.columns([3, 1])
    with c1:
        if missing_cnt > 0:
            st.caption(f"既存院データ: {done_cnt} / {total_cnt} 院 取得済み（未取得 {missing_cnt} 院）")
        else:
            st.caption(f"既存院データ: 全 {total_cnt} 院 同期済み（重み付け: 駅乗降客数×3 / 平均所得×1.5 / 総人口÷競合数×1.5）")
    with c2:
        if st.button("🔄 既存院データを同期", use_container_width=True):
            load_sheet_sales.clear()
            sales_df = load_sheet_sales()
            cached_df = _sync_existing_stores(sales_df, api_key, calc_distance_m, geocode_address, fetch_competitors_1000m)
            st.rerun()

    if cached_df.empty:
        st.info("右上の **「🔄 既存院データを同期」** ボタンを押すと、既存院の商圏データを取得し、類似院の比較と直近1年平均売上が表示されます。")
        return

    r700 = next((r for r in summary_rows if "700" in str(r.get("商圏範囲", ""))), summary_rows[0] if summary_rows else {})
    c_night = _parse_int(r700.get("夜間人口"))
    c_day = _parse_int(r700.get("昼間人口"))
    c_comp = _parse_int(r700.get("競合数"))
    c_tot_per_comp = ((c_night + c_day) / c_comp) if (c_night is not None and c_day is not None and c_comp and c_comp > 0) else None
    cur = {
        "駅乗降客数": _parse_int(str(r700.get("最寄り駅乗降客数", "")).split("：")[-1]),
        "平均所得_万円": _parse_float(r700.get("市区町村平均所得")),
        "総人口/競合数": c_tot_per_comp,
        "夜間人口_700m": c_night,
        "昼間人口_700m": c_day,
        "競合数_700m": c_comp,
    }

    merged = pd.merge(cached_df, sales_df[["院名", "平均売上_円", "売上集計"]], on="院名", how="left")
    merged["総人口/競合数"] = (pd.to_numeric(merged["夜間人口_700m"], errors="coerce") + pd.to_numeric(merged["昼間人口_700m"], errors="coerce")) / pd.to_numeric(merged["競合数_700m"], errors="coerce").replace(0, pd.NA)

    weights = {
        "駅乗降客数": 3.0,
        "平均所得_万円": 1.5,
        "総人口/競合数": 1.5,
        "夜間人口_700m": 1.0,
        "昼間人口_700m": 1.0,
        "競合数_700m": 1.0,
    }

    stats = {}
    for col in weights:
        s = pd.to_numeric(merged[col], errors="coerce").dropna()
        stats[col] = (s.mean(), s.std() if len(s) > 1 and s.std() > 0 else 1.0)

    dists = []
    for _, row in merged.iterrows():
        sq, wsum = 0.0, 0.0
        for col, w in weights.items():
            v1, v2 = cur.get(col), row.get(col)
            if v1 is not None and pd.notna(v2):
                mu, sd = stats[col]
                sq += w * (((float(v1) - mu) / sd - (float(v2) - mu) / sd) ** 2)
                wsum += w
        d = math.sqrt(sq / wsum) if wsum > 0 else 999.0
        dists.append(d)

    merged["_dist"] = dists
    merged["類似度"] = merged["_dist"].apply(lambda d: f"{max(0, min(99, int(round(100 / (1 + d * 0.6)))))}%")
    top5 = merged.sort_values("_dist").head(5)

    comp_rows = [{
        "区分": "★ 検討物件",
        "院名": geo.get("muni_tax", geo.get("muni", "候補地")),
        "類似度": "-",
        "平均月商": "-",
        "最寄り駅乗降客数": f"{cur['駅乗降客数']:,} 人/日" if cur["駅乗降客数"] is not None else "-",
        "総人口/競合数": f"{int(cur['総人口/競合数']):,} 人/院" if cur["総人口/競合数"] is not None else "-",
        "平均所得": f"{cur['平均所得_万円']:.1f} 万円" if cur["平均所得_万円"] is not None else "-",
        "夜間人口(700m)": f"{cur['夜間人口_700m']:,} 人" if cur["夜間人口_700m"] is not None else "-",
        "昼間人口(700m)": f"{cur['昼間人口_700m']:,} 人" if cur["昼間人口_700m"] is not None else "-",
        "競合数(700m)": f"{cur['競合数_700m']} 院" if cur["競合数_700m"] is not None else "-",
    }]

    for rank, (_, r) in enumerate(top5.iterrows(), 1):
        sales_str = f"{r['平均売上_円']/10000:,.1f} 万円 ({r['売上集計']})" if pd.notna(r["平均売上_円"]) else f"{r['売上集計']}"
        comp_rows.append({
            "区分": f"類似 {rank}位",
            "院名": r["院名"],
            "類似度": r["類似度"],
            "平均月商": sales_str,
            "最寄り駅乗降客数": f"{r['最寄り駅']}：{int(r['駅乗降客数']):,} 人/日" if pd.notna(r["駅乗降客数"]) else "-",
            "総人口/競合数": f"{int(r['総人口/競合数']):,} 人/院" if pd.notna(r["総人口/競合数"]) else "-",
            "平均所得": f"{float(r['平均所得_万円']):.1f} 万円" if pd.notna(r["平均所得_万円"]) else "-",
            "夜間人口(700m)": f"{int(r['夜間人口_700m']):,} 人" if pd.notna(r["夜間人口_700m"]) else "-",
            "昼間人口(700m)": f"{int(r['昼間人口_700m']):,} 人" if pd.notna(r["昼間人口_700m"]) else "-",
            "競合数(700m)": f"{int(r['競合数_700m'])} 院" if pd.notna(r["競合数_700m"]) else "-",
        })

    st.dataframe(pd.DataFrame(comp_rows), use_container_width=True, hide_index=True)

    with st.expander(f"📋 全既存院の商圏・平均月商一覧を見る（{len(merged)}院）"):
        all_show = merged.sort_values("平均売上_円", ascending=False).copy()
        all_show["平均月商(万円)"] = all_show["平均売上_円"].apply(lambda v: round(v / 10000, 1) if pd.notna(v) else None)
        all_show["総人口/競合数"] = all_show["総人口/競合数"].apply(lambda v: int(v) if pd.notna(v) else None)
        cols = ["院名", "平均月商(万円)", "売上集計", "最寄り駅", "駅乗降客数", "総人口/競合数", "平均所得_万円", "夜間人口_700m", "昼間人口_700m", "競合数_700m"]
        st.dataframe(all_show[cols], use_container_width=True, hide_index=True)
