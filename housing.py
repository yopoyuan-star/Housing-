"""台灣房市儀表板 → docs/house.html
python housing.py          先抓資料(失敗不影響),再產生網頁
python housing.py --render 只用 data/ 現有資料產生網頁
資料:data/house_vol.csv(全國每月建物買賣移轉棟數)、data/house_vol_cnty.csv(各縣市,自動抓)、
      data/house_hpi.csv(內政部住宅價格指數)、data/house_rate.csv(五大銀行新承做房貸利率)、
      data/house_snap.json(手動快照:媒體/業者最新公布值)、data/house_raw/(自動抓的原始檔,除錯用)
"""
import csv, io, json, os, sys, time, html, urllib.request
from datetime import datetime, timezone, timedelta

D = "data"
RAW = os.path.join(D, "house_raw")
UA = {"User-Agent": "Mozilla/5.0 (zscore-site house dashboard)"}
TW = timezone(timedelta(hours=8))
CNTY = ["臺北市", "新北市", "桃園市", "臺中市", "臺南市", "高雄市", "基隆市", "新竹市", "新竹縣", "苗栗縣", "彰化縣",
        "南投縣", "雲林縣", "嘉義市", "嘉義縣", "屏東縣", "宜蘭縣", "花蓮縣", "臺東縣", "澎湖縣", "金門縣", "連江縣"]


# ---------------------------------------------------------------- 抓資料(只在 GitHub Actions 上跑過才知道格式對不對)
LOG = []


def say(*a):
    t = " ".join(str(x) for x in a)
    LOG.append(t)
    print(t, flush=True)


def _get(url, n=3):
    for i in range(n):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60).read()
        except Exception as e:
            say(f"  [house] {url} 失敗 {i + 1}/{n}: {e}")
            time.sleep(5)
    return None


def _dataset(ds):
    """data.gov.tw 資料集 → 下載每個 CSV/JSON 資源,存原始檔,回傳 [(格式, bytes)]"""
    b = _get(f"https://data.gov.tw/api/v2/rest/dataset/{ds}")
    if not b:
        return []
    try:
        dist = json.loads(b)["result"]["distribution"]
    except Exception as e:
        say(f"  [house] 資料集 {ds} 格式不明: {e} {b[:300]!r}")
        return []
    out = []
    for k, d in enumerate(dist):
        fmt, url = (d.get("resourceFormat") or "").upper(), d.get("resourceDownloadUrl") or ""
        say(f"  [house] {ds} 資源 {k}: {fmt} {d.get('resourceDescription', '')[:40]} {url}")
        if fmt not in ("CSV", "JSON") and url and k < 3:
            c = _get(url, 1)
            if c:
                os.makedirs(RAW, exist_ok=True)
                open(os.path.join(RAW, f"{ds}_{k}.{(fmt or 'bin').lower()[:5]}"), "wb").write(c[:300000])
        if fmt in ("CSV", "JSON") and url:
            c = _get(url)
            if c:
                os.makedirs(RAW, exist_ok=True)
                open(os.path.join(RAW, f"{ds}_{k}.{fmt.lower()}"), "wb").write(c)
                out.append((fmt, c))
    return out


def _rows(fmt, c):
    if fmt == "JSON":
        js = json.loads(c)
        return js if isinstance(js, list) else next((v for v in js.values() if isinstance(v, list)), [])
    t = c.decode("utf-8-sig", "replace") if not c.startswith(b"\xff\xfe") else c.decode("utf-16")
    if "\ufffd" in t[:2000]:
        t = c.decode("cp950", "replace")
    return list(csv.DictReader(io.StringIO(t)))


def _ym(s):
    """'11510' / '115年10月' / '2026-10' / '202610' → '2026-10'"""
    s = "".join(ch for ch in str(s) if ch.isdigit())
    if len(s) in (5, 6) and int(s[:-2]) < 1911:          # 民國
        y, m = int(s[:-2]) + 1911, int(s[-2:])
    elif len(s) == 6:
        y, m = int(s[:4]), int(s[4:])
    else:
        return None
    return f"{y}-{m:02d}" if 1 <= m <= 12 else None


def _num(v):
    try:
        return float(str(v).replace(",", "").strip())
    except Exception:
        return None


def fetch_volume():
    """內政部 建物所有權登記 按區域別(買賣)— data.gov.tw 13898"""
    got = {}
    for fmt, c in _dataset(13898):
        rs = _rows(fmt, c)
        if not rs:
            continue
        keys = list(rs[0].keys())
        say(f"  [house] 13898 欄位: {keys}")
        k0 = keys[0]
        if "/" in str(rs[0][k0]):                       # 格式:"109年 10月/ 新北市/ 買賣", 棟數_棟
            kn = next((k for k in keys if "棟" in k), keys[1])
            for r in rs:
                parts = [x.strip() for x in str(r[k0]).split("/")]
                if len(parts) == 3 and parts[2] == "買賣" and "~" not in parts[0]:
                    ym, a, n = _ym(parts[0]), parts[1].replace("台", "臺"), _num(r[kn])
                    if ym and n is not None and a in CNTY:
                        got.setdefault(ym, {})[a] = n
            if got:
                say(f"  [house] 13898 期間 {min(got)} ~ {max(got)}")
                if max(got) < f"{datetime.now(TW).year - 1}-01":
                    say("  [house] 13898 資料太舊(政府停更),不採用")
                    return
            continue
        kd = next((k for k in keys if any(w in k for w in ("年月", "期間", "統計期", "日期", "年別"))), None)
        ka = next((k for k in keys if any(w in k for w in ("區域", "縣市", "地區"))), None)
        kb = next((k for k in keys if "棟" in k and "買賣" in k), None) or next((k for k in keys if "建物" in k and "棟" in k), None)
        if not (kd and ka and kb):
            say("  [house] 13898 對不到欄位,原始檔已存到 data/house_raw/,請把這段 log 貼給 Claude")
            continue
        for r in rs:
            ym, a, n = _ym(r[kd]), str(r[ka]).replace("台", "臺").strip(), _num(r[kb])
            if ym and n is not None and a in CNTY + ["總計", "全國", "臺灣地區"]:
                got.setdefault(ym, {})[a] = n
    if not got:
        return
    old = {r["ym"]: r for r in csv.DictReader(open(os.path.join(D, "house_vol_cnty.csv")))} if os.path.exists(os.path.join(D, "house_vol_cnty.csv")) else {}
    for ym, d in got.items():
        old[ym] = {"ym": ym, **{k: int(v) for k, v in d.items() if k in CNTY}}
    with open(os.path.join(D, "house_vol_cnty.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, ["ym"] + CNTY)
        w.writeheader()
        for ym in sorted(old):
            w.writerow(old[ym])
    # 全國:各縣市加總(22 縣市都有才算),補到 house_vol.csv
    nat = {r["ym"]: r["全國"] for r in csv.DictReader(open(os.path.join(D, "house_vol.csv")))}
    add = 0
    for ym in sorted(old):
        vals = [_num(old[ym].get(k)) for k in CNTY]
        if all(v is not None for v in vals[:21]) and ym not in nat:
            nat[ym] = str(int(sum(v or 0 for v in vals)))
            add += 1
    with open(os.path.join(D, "house_vol.csv"), "w") as f:
        f.write("ym,全國\n" + "".join(f"{k},{nat[k]}\n" for k in sorted(nat)))
    say(f"  [house] 各縣市移轉 {len(got)} 個月,全國新增 {add} 個月")


def fetch_rate():
    """中央銀行 五大銀行新承做放款金額與利率 — data.gov.tw 6551"""
    for fmt, c in _dataset(6551):
        rs = _rows(fmt, c)
        if not rs:
            continue
        keys = list(rs[0].keys())
        say(f"  [house] 6551 欄位: {keys}")
        kd = next((k for k in keys if any(w in k for w in ("期間", "年月", "日期", "Period"))), keys[0])
        kr = next((k for k in keys if "購屋" in k and "利率" in k), None)
        if not kr:
            say("  [house] 6551 找不到「購屋貸款利率」欄,請把這段 log 貼給 Claude")
            continue
        old = {r["ym"]: r["房貸利率"] for r in csv.DictReader(open(os.path.join(D, "house_rate.csv")))}
        n0 = len(old)
        for r in rs:
            ym, v = _ym(r[kd]), _num(r[kr])
            if ym and v and 0.5 < v < 10:
                old[ym] = f"{v:.3f}"
        with open(os.path.join(D, "house_rate.csv"), "w") as f:
            f.write("ym,房貸利率\n" + "".join(f"{k},{old[k]}\n" for k in sorted(old)))
        say(f"  [house] 房貸利率 {len(old)} 個月(新增 {len(old) - n0})")
        return



# ---------------------------------------------------------------- 各鄉鎮市區:內政部實價登錄季資料
LETTER = {"a": "臺北市", "b": "臺中市", "c": "基隆市", "d": "臺南市", "e": "高雄市", "f": "新北市", "g": "宜蘭縣", "h": "桃園市",
          "i": "嘉義市", "j": "新竹縣", "k": "苗栗縣", "m": "南投縣", "n": "彰化縣", "o": "新竹市", "p": "雲林縣", "q": "嘉義縣",
          "t": "屏東縣", "u": "花蓮縣", "v": "臺東縣", "w": "金門縣", "x": "澎湖縣", "z": "連江縣"}
PING = 3.30579


def _seasons(n):
    now = datetime.now(TW)
    y, q = now.year - 1911, (now.month - 1) // 3 + 1
    out = []
    for _ in range(n):
        q -= 1
        if q == 0:
            y, q = y - 1, 4
        out.append(f"{y}S{q}")
    return out                      # 新 → 舊,從上一季開始


def _median(a):
    a = sorted(a)
    n = len(a)
    return None if not n else (a[n // 2] if n % 2 else (a[n // 2 - 1] + a[n // 2]) / 2)


def fetch_dist(n_season=9):
    """實價登錄每季 zip → data/house_dist_raw.json {縣市:{區:{季:[成屋筆數, 單價中位(萬/坪), 預售筆數]}}}
    只算有建物、非單獨車位、住宅用途的買賣;單價含車位攤算(實價登錄原欄位)"""
    import zipfile
    p = os.path.join(D, "house_dist_raw.json")
    old = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}
    have = {s for c in old.values() for s in c.get("_全", {})}      # 有縣市合計的季才算抓過
    for sn in _seasons(n_season):
        if sn in have and sn not in _seasons(2):          # 舊季已抓過就跳過(最近兩季每次重抓,資料會補登)
            continue
        b = _get(f"https://plvr.land.moi.gov.tw/DownloadSeason?season={sn}&type=zip&fileName=lvr_landcsv.zip", 2)
        if not b or not b.startswith(b"PK"):
            say(f"  [house] 實價登錄 {sn} 下載不到(可能還沒公布)" + ("" if not b else f" {b[:120]!r}"))
            continue
        z = zipfile.ZipFile(io.BytesIO(b))
        names = z.namelist()
        say(f"  [house] 實價登錄 {sn}:{len(names)} 個檔,例 {names[:4]}")
        acc = {}
        for nm in names:
            base = os.path.basename(nm).lower()
            if not (base.endswith("_lvr_land_a.csv") or base.endswith("_lvr_land_b.csv")):
                continue
            cty = LETTER.get(base[0])
            kind = 0 if base.endswith("_a.csv") else 2
            if not cty:
                continue
            t = z.read(nm).decode("utf-8-sig", "replace")
            rs = list(csv.DictReader(io.StringIO(t)))
            if not rs:
                continue
            if sn == _seasons(1)[0] and cty == "臺北市" and kind == 0:
                say(f"  [house] 欄位: {list(rs[0].keys())[:12]}")
            for r in rs[1:] if rs and str(list(rs[0].values())[0]).startswith("The") else rs:
                dist = (r.get("鄉鎮市區") or "").strip()
                tgt = r.get("交易標的") or ""
                use = r.get("主要用途") or ""
                if not dist or "建物" not in tgt and kind == 0 or tgt.strip() in ("車位", "土地"):
                    continue
                if use and "住" not in use:
                    continue
                tot = acc.setdefault(cty, {}).setdefault("_全", [0, [], 0])
                cell = acc[cty].setdefault(dist, [0, [], 0])
                if kind == 2:
                    tot[2] += 1
                else:
                    tot[0] += 1
                if kind == 2:
                    cell[2] += 1
                    continue
                cell[0] += 1
                u = _num(r.get("單價元平方公尺"))
                if u and u > 0:
                    cell[1].append(u * PING / 1e4)
                    tot[1].append(u * PING / 1e4)
        for cty, dd in acc.items():
            for dist, (n, us, ps) in dd.items():
                md = _median(us)
                old.setdefault(cty, {}).setdefault(dist, {})[sn] = [n, None if md is None else round(md, 2), ps]
        say(f"  [house] 實價登錄 {sn}:{sum(len(v) for v in acc.values())} 個鄉鎮市區")
    if old:
        json.dump(old, open(p, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))


def fetch():
    for f in (fetch_volume, fetch_rate, fetch_dist):
        try:
            f()
        except Exception as e:
            say(f"  [house] {f.__name__} 失敗(不影響網頁): {e!r}")
    os.makedirs(D, exist_ok=True)
    open(os.path.join(D, "house_log.txt"), "w", encoding="utf-8").write(datetime.now(TW).strftime("%Y-%m-%d %H:%M\n") + "\n".join(LOG) + "\n")


# ---------------------------------------------------------------- 網頁
def _load(name):
    p = os.path.join(D, name)
    return list(csv.DictReader(open(p, encoding="utf-8"))) if os.path.exists(p) else []


def _pct(a, b):
    return None if a is None or not b else (a / b - 1) * 100


def _f(v, d=1, plus=True):
    return "—" if v is None else (f"{v:+.{d}f}%" if plus else f"{v:.{d}f}")


def _cls(v):
    return "" if v is None else (" class=up" if v > 0 else " class=dn" if v < 0 else "")


def _td(v, d=1):
    return f"<td data-v='{'' if v is None else round(v, 4)}'{_cls(v)}>{_f(v, d)}</td>"


def _th(cols):
    return "<tr>" + "".join(f"<th data-c={i}>{c}</th>" for i, c in enumerate(cols)) + "</tr>"


def _dist_summary():
    p = os.path.join(D, "house_dist_raw.json")
    if not os.path.exists(p):
        return None, {}, {}
    raw = json.load(open(p, encoding="utf-8"))
    ss = sorted({s for c in raw.values() for d in c.values() for s in d}, key=lambda x: (int(x.split("S")[0]), x[-1]))
    if not ss:
        return None, {}, {}
    L = ss[-1]
    y, q = int(L.split("S")[0]), int(L[-1])
    P = f"{y if q > 1 else y - 1}S{q - 1 if q > 1 else 4}"
    Y = f"{y - 1}S{q}"
    out, cty_rows = {}, {}
    for cty, dd in raw.items():
        rows = []
        tot = dd.get("_全")
        if not tot:                                  # 舊快取沒有縣市合計 → 筆數用各區加總(單價中位數無法加總,留空)
            tot = {}
            for dist, sv in dd.items():
                for sn, v in sv.items():
                    t = tot.setdefault(sn, [0, None, 0])
                    t[0] += v[0] or 0
                    t[2] += v[2] or 0
        a, b, c = tot.get(L, [None] * 3), tot.get(P, [None] * 3), tot.get(Y, [None] * 3)
        cty_rows[cty] = [a[0], _pct(a[0], b[0]), _pct(a[0], c[0]), a[1], _pct(a[1], c[1]), a[2], _pct(a[2], c[2])]
        for dist, sv in dd.items():
            if dist == "_全":
                continue
            a, b, c = sv.get(L, [None] * 3), sv.get(P, [None] * 3), sv.get(Y, [None] * 3)
            rows.append([dist, a[0], _pct(a[0], b[0]), _pct(a[0], c[0]), a[1], _pct(a[1], c[1]), a[2], _pct(a[2], c[2])])
        rows.sort(key=lambda r: -(r[1] or 0))
        out[cty] = [[x if not isinstance(x, float) else round(x, 2) for x in r] for r in rows]
    return f"{y + 1911} Q{q}", out, cty_rows


def render(out="docs/house.html"):
    vol = [(r["ym"], int(float(r["全國"]))) for r in _load("house_vol.csv")]
    hpi_rows = _load("house_hpi.csv")
    rate = [(r["ym"], float(r["房貸利率"])) for r in _load("house_rate.csv")]
    cv = _load("house_vol_cnty.csv")
    snap = json.load(open(os.path.join(D, "house_snap.json"), encoding="utf-8"))
    cities = [k for k in hpi_rows[0] if k != "q"]
    H = {c: [float(r[c]) for r in hpi_rows] for c in cities}
    Q = [r["q"] for r in hpi_rows]

    # --- 量:最新月、月增、年增、近 12 月合計
    vd = dict(vol)
    lm, ln = vol[-1]
    y, m = map(int, lm.split("-"))
    pm = f"{y if m > 1 else y - 1}-{m - 1 if m > 1 else 12:02d}"
    py = f"{y - 1}-{m:02d}"
    s12 = sum(v for _, v in vol[-12:])
    s12p = sum(vd.get(f"{int(k[:4]) - 1}-{k[5:]}", 0) for k, _ in vol[-12:])
    ytd = sum(v for k, v in vol if k.startswith(f"{y}-"))
    ytdp = sum(v for k, v in vol if k.startswith(f"{y - 1}-") and int(k[5:]) <= m)

    # --- 價:內政部住宅價格指數
    hp = []
    for c in cities:
        s = H[c]
        hi = max(s)
        hp.append([c, s[-1], _pct(s[-1], s[-2]), _pct(s[-1], s[-5]), _pct(s[-1], hi), Q[s.index(hi)], _pct(s[-1], s[0])])
    hp_tbl = "".join(f"<tr><td>{c}</td><td data-v={v}>{v:.1f}</td>{_td(q)}{_td(yy)}{_td(dd)}<td>{pk}</td>{_td(g)}</tr>"
                     for c, v, q, yy, dd, pk, g in hp)

    # --- 各縣市表:實價登錄(自動) + 移轉年增(快照);每月移轉自動資料有就用
    dq, DIST, CR = _dist_summary()
    yoy = dict((c, v) for c, v in snap["cnty_yoy"]["rows"])
    if CR and not (cv and len(cv) >= 13):
        def _n(v, d=0):
            return f"<td data-v='{'' if v is None else v}'>{'—' if v is None else (f'{v:,.{d}f}' if d else f'{int(v):,}')}</td>"
        rows = "".join(f"<tr><td>{c}</td>{_n(r[0])}{_td(r[1])}{_td(r[2])}{_n(r[3], 1)}{_td(r[4])}{_n(r[5])}{_td(r[6])}{_td(yoy.get(c))}</tr>"
                       for c in CNTY if (r := CR.get(c)))
        cn_title = f"各縣市住宅買賣 {dq}(實價登錄,自動更新)"
        cn_tbl = _th(["縣市", "成屋筆數", "季增", "年增", "單價中位(萬/坪)", "單價年增", "預售筆數", "預售年增", f"移轉棟數年增({snap['cnty_yoy']['期間']})"]) + rows
        sx = snap["six"]
        cn_note = (f"<div class=nt>成屋、預售筆數與單價來自內政部實價登錄(住宅用途、有建物的買賣,單價含車位攤算);"
                   f"最後一欄是內政部建物買賣移轉棟數的累計年增(手動快照)。實價登錄是申報資料,最近一季之後還會補登,筆數會再增加一些。</div>")
    elif cv and len(cv) >= 13:
        L = cv[-1]
        ly, lmm = int(L["ym"][:4]), int(L["ym"][5:])
        P = {r["ym"]: r for r in cv}
        pmk = f"{ly if lmm > 1 else ly - 1}-{lmm - 1 if lmm > 1 else 12:02d}"
        pyk = f"{ly - 1}-{lmm:02d}"
        rows = []
        for c in CNTY:
            n = _num(L.get(c))
            a = sum(_num(r.get(c)) or 0 for r in cv if r["ym"].startswith(f"{ly}-"))
            b = sum(_num(r.get(c)) or 0 for r in cv if r["ym"].startswith(f"{ly - 1}-") and int(r["ym"][5:]) <= lmm)
            rows.append(f"<tr><td>{c}</td><td data-v='{n or ''}'>{'—' if n is None else f'{int(n):,}'}</td>"
                        f"{_td(_pct(n, _num(P.get(pmk, {}).get(c))))}{_td(_pct(n, _num(P.get(pyk, {}).get(c))))}{_td(_pct(a, b))}</tr>")
        cn_title = f"各縣市建物買賣移轉 {ly}/{lmm:02d}(內政部,自動更新)"
        cn_tbl = _th(["縣市", "棟數", "月增", "年增", f"1~{lmm}月累計年增"]) + "".join(rows)
        cn_note = ""
    else:
        cy = snap["cnty_yoy"]
        cn_title = f"各縣市建物買賣移轉年增率 {cy['期間']}"
        cn_tbl = _th(["縣市", "累計年增"]) + "".join(f"<tr><td>{c}</td>{_td(v)}</tr>" for c, v in cy["rows"])
        sx = snap["six"]
        cn_note = (f"<details class=sub><summary>六都 {sx['期間']} 快報(媒體報導)</summary><div class=w><table class=st>"
                   + _th(["縣市", "棟數", "月增", "年增", "累計年增"])
                   + "".join(f"<tr><td>{c}</td><td data-v='{n or ''}'>{'—' if n is None else f'{n:,}'}</td>{_td(a)}{_td(b)}{_td(d)}</tr>" for c, n, a, b, d in sx["rows"])
                   + f"</table></div><div class=nt>六都合計 {sx['total'][0]:,} 棟,月增 {sx['total'][1]:+.1f}%、年增 {sx['total'][2]:+.1f}%。</div></details>"
                   + f"<div class=nt>來源:{cy['來源']}。各縣市每月棟數、月增會在自動抓取成功後換成完整表格。</div>")

    ca = snap["cathay"]
    ca_tbl = _th(["地區", "萬/坪", "季增", "年增"]) + "".join(f"<tr><td>{c}</td><td data-v={p}>{p:.2f}</td>{_td(q, 2)}{_td(yy, 2)}</tr>" for c, p, q, yy in ca["rows"])
    p5, bk = snap["presale591"], snap["broker"]
    bk_tbl = _th(["項目", "最新", "一年前", "年增"]) + "".join(
        f"<tr><td>{n}</td><td data-v={a}>{a:,}</td><td data-v={b}>{b:,}</td>{_td(_pct(a, b))}</tr>" for n, (a, b) in (("仲介(備查)", bk["仲介"]), ("代銷(備查)", bk["代銷"])))

    js = json.dumps({"q": Q, "h": H, "v": vol, "r": rate, "dq": dq, "dist": DIST}, ensure_ascii=False).replace("<", "\\u003c")
    now = datetime.now(TW).strftime("%Y/%m/%d %H:%M")
    hn = H["全國"]
    page = f"""<!doctype html><html lang=zh-Hant><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>台灣房市儀表板</title><style>
body{{font-family:-apple-system,'Noto Sans TC','PingFang TC',sans-serif;margin:0;padding:12px;background:#f6f7fb;color:#222}}
.cd{{max-width:960px;margin:0 auto 12px;background:#fff;border:1.5px solid #c9b8ec;border-radius:14px;padding:10px 14px}}
h2{{font-size:18px;margin:4px 0 8px}}h3{{font-size:15px;margin:2px 0 8px}}a{{color:#5a32a3}}
table{{border-collapse:collapse;width:100%;font-size:13px}}td,th{{padding:5px 7px;border-bottom:1px solid #eee;text-align:right;white-space:nowrap}}
td:first-child,th:first-child{{text-align:left}}th{{background:#f3eefb;position:sticky;top:0}}
.st th{{cursor:pointer;user-select:none}}.st th:after{{content:' ⇅';color:#bbb;font-size:11px}}.st th.a:after{{content:' ▲';color:#5a32a3}}.st th.d:after{{content:' ▼';color:#5a32a3}}
.up{{color:#c0392b}}.dn{{color:#1e8449}}.w{{overflow-x:auto}}
.k{{display:flex;flex-wrap:wrap;gap:8px}}.k>div{{flex:1 1 140px;border:1px solid #e3dcf3;border-radius:10px;padding:6px 10px;background:#fcfaff}}
.k b{{font-size:19px;color:#5a32a3;display:block}}.k small{{color:#777}}
.nt{{font-size:12px;color:#6b4e00;background:#fff8e1;border:1px solid #f0d48a;border-radius:8px;padding:6px 10px;margin-top:8px;line-height:1.6}}
.chips{{display:flex;flex-wrap:wrap;gap:6px;margin:4px 0 6px}}.chips span{{font-size:12px;padding:3px 9px;border-radius:12px;border:1.5px solid;cursor:pointer;user-select:none}}
.chips span.off{{opacity:.35}}.rd{{font-size:12.5px;color:#444;min-height:20px;margin:2px 0}}svg{{display:block;width:100%;height:auto;touch-action:pan-y}}
.hint{{font-size:12px;color:#5a32a3;margin:-4px 0 6px}}#ct td:first-child{{color:#5a32a3;cursor:pointer;text-decoration:underline dotted}}#ct tr.sel td{{background:#f3eefb}}
#dt td:first-child,#dt th:first-child{{position:sticky;left:0;z-index:1}}#dt td:first-child{{background:#fcfaff;font-weight:600}}#dt th:first-child{{z-index:2}}#dp{{margin-top:8px}}#dp .box{{border:1.5px solid #c9b8ec;border-radius:10px;padding:8px 10px;background:#fcfaff}}#dp h4{{margin:0 0 6px;font-size:14px}}#dp .x{{float:right;cursor:pointer;color:#888}}
details.sub{{margin-top:8px}}details.sub summary{{cursor:pointer;font-size:13px;color:#5a32a3}}
</style></head><body>
<div class=cd><h2>🏠 台灣房市儀表板 <small style="color:#888;font-weight:400;font-size:12px">更新 {now}・<a href="https://yopoyuan-star.github.io/Z-score/zscore.html">回 6/6 主頁</a></small></h2>
<div class=k>
<div><small>全國建物買賣移轉 {lm.replace('-', '/')}</small><b>{ln:,} 棟</b><small>月增 {_f(_pct(ln, vd.get(pm)))}・年增 {_f(_pct(ln, vd.get(py)))}</small></div>
<div><small>{y} 年 1~{m} 月累計</small><b>{ytd / 1e4:.2f} 萬棟</b><small>年增 {_f(_pct(ytd, ytdp))}</small></div>
<div><small>近 12 個月合計</small><b>{s12 / 1e4:.1f} 萬棟</b><small>前一年同期 {s12p / 1e4:.1f} 萬棟({_f(_pct(s12, s12p))})</small></div>
<div><small>住宅價格指數(全國 {Q[-1]})</small><b>{hn[-1]:.1f}</b><small>年增 {_f(_pct(hn[-1], hn[-5]))}・距高點 {_f(_pct(hn[-1], max(hn)))}</small></div>
<div><small>五大銀行新承做房貸利率 {rate[-1][0].replace('-', '/')}</small><b>{rate[-1][1]:.3f}%</b><small>一年前 {dict(rate).get(f"{int(rate[-1][0][:4]) - 1}{rate[-1][0][4:]}", 0):.3f}%</small></div>
</div></div>

<div class=cd><h3>📈 房價走勢:內政部住宅價格指數(2020 Q1 = 104.7 起,按季)</h3>
<div class=chips id=hc></div><div class=rd id=hr>手指/滑鼠移到圖上看數字</div><svg id=hs viewBox="0 0 760 300"></svg>
<div class=w><table class=st id=ht>{_th(["地區", "最新指數", "季增", "年增", "距高點", "高點", "2020Q1 以來"])}{hp_tbl}</table></div>
<div class=nt>住宅價格指數是內政部用實價登錄算的「同品質房子」價格變化,看的是中古屋與新成屋,不含預售。按表頭可以排序。</div></div>

<div class=cd><h3>📊 成交量:全國每月建物買賣移轉棟數(柱)與近 12 個月合計(線)</h3>
<div class=rd id=vr>手指/滑鼠移到圖上看數字</div><svg id=vs viewBox="0 0 760 280"></svg>
<div class=nt>近 12 個月合計可以去掉季節性(2 月過年、12 月趕交屋)。2024 年 9 月起第七波信用管制,12 個月合計從約 35 萬棟掉到 26 萬棟上下。</div></div>

<div class=cd><h3>🗺 {cn_title}</h3><div class=hint>👉 點縣市名稱看各鄉鎮市區</div><div class=w><table class=st id=ct>{cn_tbl}</table></div>
<div id=dp></div>{cn_note}</div>

<div class=cd><h3>💰 新推案價格:國泰房地產指數 {ca['期間']}</h3><div class=w><table class=st>{ca_tbl}</table></div>
<div class=nt>國泰指數看的是新推案「可能成交價」,跟上面內政部指數口徑不同,不能直接比。</div></div>

<div class=cd><h3>🏗 預售屋推案量 {ca['期間']}</h3><div class=k>
<div><small>國泰:新推個案</small><b>{ca['推案件數']} 件</b><small>{ca['推案戶數']:,} 戶,季增 {ca['戶數季增']}%</small></div>
<div><small>國泰:總推案金額</small><b>{ca['推案金額億']:,} 億</b><small>季增 {ca['金額季增']}%;30 天銷售率 {ca['銷售率30天']}%</small></div>
<div><small>591:六都+新竹新案總銷</small><b>{p5['六都新竹總銷億']:,} 億</b><small>季增 {p5['季增']}%・年增 {p5['年增']}%;前三季全國 {p5['前三季全國兆']} 兆,7 年新低</small></div></div></div>

<div class=cd><h3>🏢 不動產經紀業家數({bk['期間']})</h3><div class=w><table class=st>{bk_tbl}</table></div><div class=nt>{bk['註']}。房仲家數每月資料之後再接上,才算得出月增。</div></div>

<div class=cd><h3>🏦 五大銀行新承做購屋貸款利率</h3><div class=rd id=rr>手指/滑鼠移到圖上看數字</div><svg id=rs viewBox="0 0 760 200"></svg></div>

<div class=cd><h3>🧪 何時買房相對好:回測(資料補齊後才跑)</h3>
<div class=nt>要驗證的訊號:移轉量年減 ≥ 20% 或創 10 年新低、房仲家數由增轉減、預售推案大減、房貸利率與信用管制轉向,以及這些訊號的組合 × 各縣市;
每個訊號都會列出筆數、勝率、平均漲跌、<b>賺賠比</b>、最差一成與前後段檢查。目前全國房價指數只接到 2020 年起的 26 季,樣本太少,<b>這一區還沒有回測數字</b>。</div></div>

<div class=cd style="font-size:12px;color:#666;line-height:1.7">資料來源:內政部建物所有權登記(買賣)、內政部住宅價格指數、中央銀行五大銀行新承做放款利率(經好房價整理的公開資料);
六都地政局、國泰房地產指數、591 新建案、內政部不動產服務業資訊系統(媒體報導)。以上是歷史統計,不是投資建議。</div>

<script>
const D={js};
const COL={{"全國":"#222","臺北市":"#c0392b","新北市":"#e67e22","桃園市":"#16a085","臺中市":"#2e86c1","臺南市":"#8e44ad","高雄市":"#b7950b"}};
const on=new Set(["全國","臺北市","臺中市","高雄市"]);
const NS="http://www.w3.org/2000/svg";const WW=innerWidth<600?440:760;
function el(t,a,p){{const e=document.createElementNS(NS,t);for(const k in a)e.setAttribute(k,a[k]);if(p)p.appendChild(e);return e}}
function axis(svg,W,H,L,R,T,B,lo,hi,fmt,n){{svg.setAttribute("viewBox","0 0 "+W+" "+H);for(let i=0;i<=n;i++){{const v=lo+(hi-lo)*i/n,y=T+(hi-v)/(hi-lo)*(H-T-B);
 el("line",{{x1:L,x2:W-R,y1:y,y2:y,stroke:"#eee"}},svg);const t=el("text",{{x:L-5,y:y+3,"font-size":10,fill:"#999","text-anchor":"end"}},svg);t.textContent=fmt(v)}}}}
function hover(svg,W,L,R,n,cb,rd){{const ln=el("line",{{y1:0,y2:9999,stroke:"#999","stroke-dasharray":"3 3",visibility:"hidden"}},svg);
 function mv(ev){{const r=svg.getBoundingClientRect(),cx=(ev.touches?ev.touches[0].clientX:ev.clientX);const x=(cx-r.left)/r.width*W;
  let i=Math.round((x-L)/(W-L-R)*(n-1));i=Math.max(0,Math.min(n-1,i));const xx=L+i*(W-L-R)/(n-1);ln.setAttribute("x1",xx);ln.setAttribute("x2",xx);ln.setAttribute("visibility","visible");rd.innerHTML=cb(i)}}
 svg.addEventListener("mousemove",mv);svg.addEventListener("touchmove",mv,{{passive:true}});svg.addEventListener("touchstart",mv,{{passive:true}})}}
function drawH(){{const svg=document.getElementById("hs");svg.innerHTML="";const W=WW,H=WW<600?280:300,L=40,R=14,T=10,B=24,n=D.q.length;
 let lo=1e9,hi=-1e9;on.forEach(c=>D.h[c].forEach(v=>{{lo=Math.min(lo,v);hi=Math.max(hi,v)}}));if(!on.size){{lo=90;hi=170}}lo=Math.floor(lo/10)*10;hi=Math.ceil(hi/10)*10;
 axis(svg,W,H,L,R,T,B,lo,hi,v=>v.toFixed(0),(hi-lo)/10<=7?(hi-lo)/10:(hi-lo)/20);const X=i=>L+i*(W-L-R)/(n-1),Y=v=>T+(hi-v)/(hi-lo)*(H-T-B);
 D.q.forEach((q,i)=>{{if(q.endsWith("Q1")){{const t=el("text",{{x:X(i),y:H-6,"font-size":10,fill:"#888","text-anchor":"middle"}},svg);t.textContent=q.slice(0,4)}}}});
 const i9=D.q.indexOf("2024Q3");if(i9>=0){{el("line",{{x1:X(i9),x2:X(i9),y1:T,y2:H-B,stroke:"#c0392b","stroke-dasharray":"4 3","stroke-width":1}},svg);
  const t=el("text",{{x:X(i9)+4,y:T+10,"font-size":10,fill:"#c0392b"}},svg);t.textContent="第七波信用管制"}}
 on.forEach(c=>{{el("polyline",{{points:D.h[c].map((v,i)=>X(i).toFixed(1)+","+Y(v).toFixed(1)).join(" "),fill:"none",stroke:COL[c],"stroke-width":c=="全國"?2.6:1.8}},svg)}});
 hover(svg,W,L,R,n,i=>"<b>"+D.q[i]+"</b> "+[...on].map(c=>"<span style='color:"+COL[c]+"'>"+c+" "+D.h[c][i].toFixed(1)+"</span>").join("　"),document.getElementById("hr"))}}
const hc=document.getElementById("hc");Object.keys(D.h).forEach(c=>{{const s=document.createElement("span");s.textContent=c;s.style.borderColor=COL[c];s.style.color=COL[c];
 if(!on.has(c))s.className="off";s.onclick=()=>{{on.has(c)?on.delete(c):on.add(c);s.className=on.has(c)?"":"off";drawH()}};hc.appendChild(s)}});drawH();
(function(){{const svg=document.getElementById("vs"),W=WW,H=WW<600?260:280,L=44,R=40,T=10,B=24,v=D.v,n=v.length;
 const hi=40000,X=i=>L+i*(W-L-R)/(n-1),Y=x=>T+(hi-x)/hi*(H-T-B);axis(svg,W,H,L,R,T,B,0,hi,x=>(x/1e4).toFixed(0)+"萬",4);
 const bw=Math.max(1,(W-L-R)/n-1.2);v.forEach((d,i)=>{{el("rect",{{x:X(i)-bw/2,y:Y(d[1]),width:bw,height:H-B-Y(d[1]),fill:"#b9a6e3"}},svg);
  if(d[0].endsWith("-01")){{const t=el("text",{{x:X(i),y:H-6,"font-size":10,fill:"#888","text-anchor":"middle"}},svg);t.textContent=d[0].slice(2,4)}}}});
 const s=[];for(let i=11;i<n;i++){{let a=0;for(let j=i-11;j<=i;j++)a+=v[j][1];s.push([i,a])}};const hi2=400000,Y2=x=>T+(hi2-x)/hi2*(H-T-B);
 el("polyline",{{points:s.map(([i,a])=>X(i).toFixed(1)+","+Y2(a).toFixed(1)).join(" "),fill:"none",stroke:"#5a32a3","stroke-width":2.2}},svg);
 [100000,200000,300000,400000].forEach(x=>{{const t=el("text",{{x:W-R+4,y:Y2(x)+3,"font-size":10,fill:"#5a32a3"}},svg);t.textContent=(x/1e4)+"萬"}});
 const S=Object.fromEntries(s);hover(svg,W,L,R,n,i=>"<b>"+v[i][0].replace("-","/")+"</b> 當月 "+v[i][1].toLocaleString()+" 棟"+(S[i]?"　近 12 月合計 "+(S[i]/1e4).toFixed(1)+" 萬棟":""),document.getElementById("vr"))}})();
(function(){{const svg=document.getElementById("rs"),W=WW,H=WW<600?190:200,L=44,R=14,T=10,B=24,r=D.r,n=r.length;let lo=1e9,hi=-1e9;r.forEach(d=>{{lo=Math.min(lo,d[1]);hi=Math.max(hi,d[1])}});
 lo=Math.floor(lo*10)/10;hi=Math.ceil(hi*10)/10;axis(svg,W,H,L,R,T,B,lo,hi,x=>x.toFixed(2)+"%",4);const X=i=>L+i*(W-L-R)/(n-1),Y=x=>T+(hi-x)/(hi-lo)*(H-T-B);
 r.forEach((d,i)=>{{if(d[0].endsWith("-01")){{const t=el("text",{{x:X(i),y:H-6,"font-size":10,fill:"#888","text-anchor":"middle"}},svg);t.textContent=d[0].slice(0,4)}}}});
 el("polyline",{{points:r.map((d,i)=>X(i).toFixed(1)+","+Y(d[1]).toFixed(1)).join(" "),fill:"none",stroke:"#2e86c1","stroke-width":2.2}},svg);
 hover(svg,W,L,R,n,i=>"<b>"+r[i][0].replace("-","/")+"</b> "+r[i][1].toFixed(3)+"%",document.getElementById("rr"))}})();

function esc(t){{return String(t).replace(/[&<>"']/g,c=>({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}})[c])}}
function pc(v){{return v==null?"<td data-v=''>—</td>":"<td data-v='"+v+"' class="+(v>0?"up":v<0?"dn":"")+">"+(v>0?"+":"")+v.toFixed(1)+"%</td>"}}
function nm(v,d){{return "<td data-v='"+(v==null?"":v)+"'>"+(v==null?"—":(d?v.toFixed(d):v.toLocaleString()))+"</td>"}}
function sortable(tb){{const hs=tb.querySelectorAll("th");hs.forEach((h,c)=>h.onclick=()=>{{
 const dir=h.classList.contains("d")?1:-1;hs.forEach(x=>x.classList.remove("a","d"));h.classList.add(dir>0?"a":"d");
 const rows=[...tb.querySelectorAll("tr")].slice(1);
 const key=r=>{{const td=r.children[c];if(!td)return null;const v=td.dataset.v;if(v!==undefined)return v===""?null:+v;return td.textContent}};
 rows.sort((a,b)=>{{const x=key(a),y=key(b);if(x===null)return 1;if(y===null)return -1;return (typeof x=="number"?x-y:String(x).localeCompare(String(y),"zh-Hant"))*dir}});
 const pa=rows[0].parentNode;rows.forEach(r=>pa.appendChild(r))}})}}
function closeDP(){{document.getElementById("dp").innerHTML="";document.querySelectorAll("#ct tr.sel").forEach(x=>x.classList.remove("sel"))}}
function showDist(c,tr){{const dp=document.getElementById("dp");document.querySelectorAll("#ct tr.sel").forEach(x=>x.classList.remove("sel"));
 const rows=(D.dist||{{}})[c];
 if(!rows||!rows.length){{dp.innerHTML="<div class=box><span class=x onclick=closeDP()>✕</span><h4>"+esc(c)+"</h4><div class=nt style='margin:0'>各鄉鎮市區資料要等自動抓取內政部實價登錄後才會出現(第一次執行 House dashboard 之後)。</div></div>";return}}
 tr.classList.add("sel");
 let h="<div class=box><span class=x onclick=closeDP()>✕ 收起</span><h4>"+esc(c)+" 各鄉鎮市區・"+esc(D.dq)+"(實價登錄)</h4><div class=w><table class=st id=dt><tr><th>鄉鎮市區</th><th>成屋筆數</th><th>季增</th><th>年增</th><th>單價中位(萬/坪)</th><th>單價年增</th><th>預售筆數</th><th>預售年增</th></tr>";
 rows.forEach(r=>{{h+="<tr><td>"+esc(r[0])+"</td>"+nm(r[1])+pc(r[2])+pc(r[3])+nm(r[4],1)+pc(r[5])+nm(r[6])+pc(r[7])+"</tr>"}});
 h+="</table></div><div class=nt>住宅用途、有建物的買賣才算;單價為實價登錄「每平方公尺單價」換算成每坪,含車位攤算。筆數少的區(例如一季不到 10 筆)單價容易跳動,看趨勢就好。按表頭可排序。</div></div>";
 dp.innerHTML=h;sortable(document.getElementById("dt"));dp.scrollIntoView({{behavior:"smooth",block:"nearest"}})}}
document.querySelectorAll("#ct tr").forEach((tr,i)=>{{if(!i)return;const td=tr.children[0];td.onclick=()=>showDist(td.textContent.trim(),tr)}});
document.querySelectorAll("table.st").forEach(sortable);
</script></body></html>"""
    os.makedirs(os.path.dirname(out), exist_ok=True)
    open(out, "w", encoding="utf-8").write(page)
    idx = os.path.join(os.path.dirname(out), "index.html")          # 網址只打到資料夾時自動轉到 house.html
    if not os.path.exists(idx):
        open(idx, "w").write('<meta http-equiv="refresh" content="0; url=house.html">')
    say(f"  [house] 寫出 {out}")


if __name__ == "__main__":
    if "--render" not in sys.argv:
        fetch()
    render()
