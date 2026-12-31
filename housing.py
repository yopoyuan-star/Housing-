"""台灣房市儀表板 → docs/house.html
python housing.py          先抓資料(失敗不影響),再產生網頁
python housing.py --render 只用 data/ 現有資料產生網頁
資料:data/house_vol.csv(全國每月建物買賣移轉棟數)、data/house_vol_cnty.csv(各縣市,自動抓)、
      data/house_hpi.csv(內政部住宅價格指數)、data/house_rate.csv(五大銀行新承做房貸利率)、
      data/house_snap.json(手動快照:媒體/業者最新公布值)、data/house_raw/(自動抓的原始檔,除錯用)
"""
import re
import subprocess
import csv, io, json, os, sys, time, html, urllib.request
csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))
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
    from urllib.parse import quote
    url = quote(url, safe=":/?&=%,#+;~")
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
    import re
    mm = re.match(r"\s*(\d{2,4})\s*年\s*(\d{1,2})\s*月", str(s))
    if mm:
        y, m = int(mm.group(1)), int(mm.group(2))
        y = y + 1911 if y < 1911 else y
        return f"{y}-{m:02d}" if 1 <= m <= 12 else None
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


STATIS = ("https://statis.moi.gov.tw/micst/webMain.aspx?sys=220&kind=21&type=1&funid=c0510302&cycle=41&outmode=12&utf=1"
          "&compmode=0&outkind=3&fldlst=11&codspc0=0,2,3,2,6,1,9,1,12,1,15,16,&codspc1=0,14,&ym={ym}&ymt={ymt}")


def fetch_volume(start=2008):
    """內政部統計查詢網:建物所有權登記─按區域別(買賣),一次查一年(回傳每個月)→ data/house_vol_cnty.csv(22 縣市)+ 全國補到 house_vol.csv"""
    pc = os.path.join(D, "house_vol_cnty.csv")
    old = {r["ym"]: r for r in csv.DictReader(open(pc, encoding="utf-8"))} if os.path.exists(pc) else {}
    now = datetime.now(TW)
    years = [y for y in range(start, now.year + 1)
             if y >= now.year - 1 or sum(f"{y}-{m:02d}" in old for m in range(1, 13)) < 12]   # 今年、去年每次重查
    say(f"  [house] 統計查詢網:要查 {years}")
    nat_add, got = {}, set()
    for y in years:
        roc = y - 1911
        b = _get(STATIS.format(ym=f"{roc}01", ymt=f"{roc}12"), 2)
        if not b:
            continue
        rows = {}
        for r in _rows("CSV", b):
            v = list(r.values())
            if len(v) < 2:
                continue
            parts = [x.strip() for x in str(v[0]).split("/")]
            if len(parts) != 3 or parts[2] != "買賣" or "~" in parts[0]:
                continue
            ym, a, n = _ym(parts[0]), parts[1].replace("台", "臺"), _num(v[1])
            if not ym or n is None:
                continue
            if a in CNTY:
                rows.setdefault(ym, {})[a] = int(n)
            elif "總計" in a:
                nat_add[ym] = int(n)
        ok = sorted(k for k, d in rows.items() if len(d) >= 20)
        for k in ok:
            old[k] = {"ym": k, **rows[k]}
        got.update(ok)
        say(f"  [house] {y} 年:{len(ok)} 個月" + ("" if ok else f",回應前 200 字:{b[:200].decode('utf-8', 'replace')!r}"))
        time.sleep(0.5)
    say(f"  [house] 各縣市移轉:這次拿到 {len(got)} 個月,共 {len(old)} 個月" + (f",最新 {max(old)}" if old else ""))
    if not old:
        return
    with open(pc, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, ["ym"] + CNTY)
        w.writeheader()
        for k in sorted(old):
            w.writerow({c: old[k].get(c, "") for c in ["ym"] + CNTY})
    pv = os.path.join(D, "house_vol.csv")
    nat = {r["ym"]: r["全國"] for r in csv.DictReader(open(pv, encoding="utf-8"))}
    diff = [(k, int(nat[k]), v) for k, v in sorted(nat_add.items()) if k in nat and int(nat[k]) != v]
    if diff:
        say(f"  [house] 全國數字和原有資料不同(以內政部為準):{diff[:6]}")
    nat.update({k: str(v) for k, v in nat_add.items()})
    with open(pv, "w", encoding="utf-8") as f:
        f.write("ym,全國\n" + "".join(f"{k},{nat[k]}\n" for k in sorted(nat)))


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


def _age(r):
    """屋齡(年):交易年月日 − 建築完成年月,民國 7 位數;算不出來回傳 -1"""
    try:
        t, c = str(r.get("交易年月日") or "").strip(), str(r.get("建築完成年月") or "").strip()
        if len(t) < 6 or len(c) < 6:
            return -1
        ty, tm = int(t[:-4]), int(t[-4:-2])
        cy, cm = int(c[:-4]) if len(c) >= 7 else int(c[:-2]), int(c[-4:-2]) if len(c) >= 7 else int(c[-2:])
        return (ty - cy) + (tm - cm) / 12
    except Exception:
        return -1


def _median(a):
    a = sorted(a)
    n = len(a)
    return None if not n else (a[n // 2] if n % 2 else (a[n // 2 - 1] + a[n // 2]) / 2)


def fetch_dist(n_season=None):
    """實價登錄每季 zip → data/house_dist_raw.json {縣市:{區:{季:[成屋筆數, 單價中位(萬/坪), 預售筆數]}}}
    只算有建物、非單獨車位、住宅用途的買賣;單價含車位攤算(實價登錄原欄位)"""
    import zipfile
    p = os.path.join(D, "house_dist_raw.json")
    old = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}
    have = {s for c in old.values() for s, v in c.get("_全", {}).items() if len(v) >= 6}   # 有預售單價的季才算抓過
    pp = os.path.join(D, "house_presale.json")             # {nat:{季:[筆數,單價中位]}, proj:{縣市:{區:{案名:{季:[筆數,單價中位,總價中位]}}}}}
    pres = json.load(open(pp, encoding="utf-8")) if os.path.exists(pp) else {"nat": {}, "proj": {}}
    if n_season is None:                                   # 從 2012 Q4(101S4)補到上一季
        now = datetime.now(TW)
        n_season = (now.year - 2012) * 4 + (now.month - 1) // 3 - 3
    t0 = time.time()
    for sn in _seasons(n_season):
        if time.time() - t0 > 2400:                        # 一次最多跑 40 分鐘,沒抓完的下次接著抓
            say("  [house] 實價登錄:時間到,剩下的季下次再抓")
            break
        if sn in have and sn not in _seasons(2):          # 舊季已抓過就跳過(最近兩季每次重抓,資料會補登)
            continue
        b = _get(f"https://plvr.land.moi.gov.tw/DownloadSeason?season={sn}&type=zip&fileName=lvr_landcsv.zip", 2)
        if not b or not b.startswith(b"PK"):
            say(f"  [house] 實價登錄 {sn} 下載不到(可能還沒公布)" + ("" if not b else f" {b[:120]!r}"))
            continue
        try:
            _one_season(sn, b, old, pres)
            json.dump(pres, open(pp, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
        except Exception as e:
            say(f"  [house] 實價登錄 {sn} 處理失敗,跳過:{e!r}")
            continue
        json.dump(old, open(p, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))   # 每季存一次


def _one_season(sn, b, old, pres):
    import zipfile
    if True:
        z = zipfile.ZipFile(io.BytesIO(b))
        names = z.namelist()
        say(f"  [house] 實價登錄 {sn}:{len(names)} 個檔,例 {names[:4]}")
        acc, nat, prj = {}, [0, []], {}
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
                if kind == 2 and (r.get("解約情形") or "").strip():       # 已解約的預售不算
                    continue
                tot = acc.setdefault(cty, {}).setdefault("_全", [0, [], 0, [], []])
                cell = acc[cty].setdefault(dist, [0, [], 0, [], []])
                if kind == 2:
                    tot[2] += 1
                else:
                    tot[0] += 1
                if kind == 2:
                    cell[2] += 1
                    nat[0] += 1
                    u, tp = _num(r.get("單價元平方公尺")), _num(r.get("總價元"))
                    pj = prj.setdefault(cty, {}).setdefault(dist, {}).setdefault((r.get("建案名稱") or "").strip() or "(未填案名)", [0, [], []])
                    pj[0] += 1
                    if u and u > 0:
                        for a in (cell[4], tot[4], nat[1], pj[1]):
                            a.append(u * PING / 1e4)
                    if tp and tp > 0:
                        pj[2].append(tp / 1e4)
                    continue
                cell[0] += 1
                u = _num(r.get("單價元平方公尺") or next((v for k, v in r.items() if k and "單價" in k and "平方公尺" in k), None))
                if u and u > 0:
                    cell[1].append(u * PING / 1e4)
                    tot[1].append(u * PING / 1e4)
                    if _age(r) >= 3:                     # 中古屋(屋齡 3 年以上):少受新成屋交屋影響,回測用
                        cell[3].append(u * PING / 1e4)
                        tot[3].append(u * PING / 1e4)
        for cty, dd in acc.items():
            for dist, (n, us, ps, uo, up) in dd.items():
                md, mo, mp = _median(us), _median(uo), _median(up)
                old.setdefault(cty, {}).setdefault(dist, {})[sn] = [n, None if md is None else round(md, 2), ps,
                                                                     None if mo is None else round(mo, 2), len(uo),
                                                                     None if mp is None else round(mp, 2)]
        rd2 = lambda a, d: None if not a else round(_median(a), d)
        pres["nat"][sn] = [nat[0], rd2(nat[1], 2)]
        keep = set(_seasons(PJ_KEEP))
        for c in pres["proj"].values():                      # 只留近 2 年的建案明細;這一季整批換新
            for dd in c.values():
                for k in list(dd):
                    dd[k] = {q: v for q, v in dd[k].items() if q in keep and q != sn}
                    if not dd[k]:
                        del dd[k]
        if sn in keep:
            for c, a in prj.items():
                for dist, dd in a.items():
                    for k, (n, u, tp) in dd.items():
                        pres["proj"].setdefault(c, {}).setdefault(dist, {}).setdefault(k, {})[sn] = [n, rd2(u, 1), rd2(tp, 0)]
        say(f"  [house] 實價登錄 {sn}:{sum(len(v) for v in acc.values())} 個鄉鎮市區")


PJ_KEEP = 8                                                  # 建案成交明細保留近 8 季


def _case_rows(b):
    """預售屋備查檔(xls)→ [[區, 案名, 起造人, 戶數, 備查日 YYYY-MM-DD, 編號, 街道, 基地地號]]"""
    out, H = [], None
    for r in _sheet_rows(b, "xls"):
        if r[0] == "#表":
            if out:                                          # 只讀第一張工作表
                break
            H = None
        elif H is None:
            H = {k: i for i, k in enumerate(r)} if "建案名稱" in r and "起造人" in r else None
        elif r[0] != "TOWN":
            g = lambda k: r[H[k]] if k in H and H[k] < len(r) else ""
            hh = re.findall(r"(\d+)\s*戶", g("層棟戶數")) or re.findall(r"^\s*(\d+)\s*$", g("層棟戶數"))
            d = re.sub(r"\D", "", g("申報備查日期")).zfill(7)
            if g("建案名稱") and len(d) == 7 and d != "0000000":
                out.append([g("鄉鎮市區"), g("建案名稱"), g("起造人"), int(hh[-1]) if hh else None,
                            f"{int(d[:3]) + 1911}-{d[3:5]}-{d[5:]}", g("編號"), g("坐落街道"), g("坐落基地")])
    return out


def fetch_case():
    """內政部「預售備查建案下載」每縣市一個 xls → data/house_case.json {縣市: [[區, 案名, 起造人, 戶數, 備查日, 編號]]}"""
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "xlrd", "openpyxl"], check=False)
    p = os.path.join(D, "house_case.json")
    old = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}
    got = []
    for k, c in LETTER.items():
        b = _get(f"https://plvr.land.moi.gov.tw/Download?PayType=saleremark&fileName={k}_lvr_buildcase.xls", 4)
        time.sleep(1.5)
        try:
            rows = _case_rows(b) if b and (b[:2] == b"PK" or b[:4] == b"\xd0\xcf\x11\xe0") else []
        except Exception as e:
            say(f"  [house] 預售備查 {c} 解析失敗: {e!r}")
            rows = []
        if rows:
            old[c] = rows
            got.append(f"{c}{len(rows)}")
        else:
            say(f"  [house] 預售備查 {c}:沒有資料 {(b or b'')[:80]!r}")
    if got:
        json.dump(old, open(p, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
        mh = sum(1 for v in old.values() for r in v if r[3] is None)
        say(f"  [house] 預售備查:{' '.join(got)};沒寫戶數 {mh} 案")


POI_Q = {"park": 'nwr["leisure"="park"]["name"]', "rail": 'nwr["railway"="station"]["name"]',
         "school": 'nwr["amenity"~"^(school|college|university)$"]["name"]', "mall": 'nwr["shop"~"^(mall|department_store)$"]["name"]',
         "shop": 'nwr["shop"~"^(supermarket|convenience)$"]["name"]',
         "lib": 'nwr["amenity"="library"]["name"]',
         "civ": 'nwr["name"~"運動中心|文化中心|巨蛋|美術館|運動場|體育場|田徑場|棒球場|足球場|桃園市立.*體育館"][!"highway"][!"public_transport"][!"railway"][!"shop"]'}
CIV = ("lib", "spt", "nsc", "art", "cul", "dom")                # 圖書館、運動場、國民運動中心、美術館、文化中心、巨蛋
POI_SRV = ["https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter", "https://overpass.kumi.systems/api/interpreter"]
POI_BOX = "(21.85,119.3,25.35,122.1)"                         # 本島、澎湖


def _poi_kind(cat, t):
    """OSM 標籤 → (類別, 名稱);不要的回傳 None"""
    n = (t.get("name:zh-Hant") or t.get("name") or "").strip()
    if not n:
        return None
    if cat == "rail":
        if t.get("station") in ("subway", "light_rail", "monorail") or t.get("subway") == "yes" or t.get("light_rail") == "yes" or re.search(r"捷運|輕軌", (t.get("network") or "") + (t.get("operator") or "") + n):
            return "mrt", n
        return ("hsr" if "高鐵" in n + (t.get("operator") or "") + (t.get("network") or "") or "高速鐵路" in (t.get("operator") or "") else "tra"), n
    if cat == "lib":                                          # 學校、漫畫、租書不算
        return None if re.search(r"大學|學院|國小|國中|高中|高職|小學|中學|學校|系圖|漫畫|租書|K書|自修", n) else ("lib", n)
    if cat == "civ":
        if t.get("amenity") in ("parking", "parking_entrance", "bus_station", "toilets", "fuel", "bicycle_rental") or re.search(
                r"停車|公車|站牌|YouBike|出入口|大學|學院|國小|國中|高中|高職|小學|中學|學校|廁所|餐廳|預定|舊址|遺址|社區|大樓管理", n):
            return None
        w = "興建中" if t.get("landuse") == "construction" or t.get("building") == "construction" or "construction" in t or re.search(r"興建|工程", n) else ""
        k = ("dom" if "巨蛋" in n or re.search("桃園市立.*體育館", n) else "nsc" if "運動中心" in n and re.search(r"國民|全民|市民|區|市|兒童", n) else "art" if re.search(r"美術館$|美術館[((]", n) else
             "cul" if "文化中心" in n else "spt" if re.search(r"運動場|體育場|田徑場|棒球場|足球場", n) else None)
        return (k, n, w) if k else None
    if cat == "park" and re.search(r"用地|預定", n):
        return None
    if cat == "school":
        if re.search(r"補習|幼兒園|駕訓|語言|安親|道場|分班", n):
            return None
        return ("uni" if t.get("amenity") != "school" or re.search(r"大學|學院|專科", n) else "ele" if re.search(r"國小|小學|國民小學", n) else
                "jun" if re.search(r"國中|國民中學|中學國中", n) else "sen" if re.search(r"高中|高級|高工|高商|中學|家商|工商", n) else "oth"), n
    if cat == "shop":
        b = n + (t.get("brand") or "")
        if re.search(r"蝦皮|店到店|菸酒|檳榔", b):
            return None
        if "全聯" in b:
            return "px", "全聯福利中心" if "全聯" in n else n
        m = re.search(r"7-?(?:ELEVEN|11)|統一超商|全家|萊爾富|Hi-?Life|OK超商|OK便利|OK ?mart", b, re.I)
        if m:
            k = m.group(0).lower()
            return "conv", "7-ELEVEN" if k[0] == "7" or "統一" in k else "全家" if "全家" in k else "萊爾富" if "萊" in k or "hi" in k else "OK 超商"
        return ("sup", n) if t.get("shop") == "supermarket" else None
    return cat, n


# 台中捷運藍線 20 站(2026 動工):市府「配合藍線都市計畫變更」公展簡報的車站路口。OpenStreetMap 沒有車站時才用:兩條路的交叉點 → 查不到再用附近地標(位置約略)
_TB, _WB, _EB = "[臺台]灣大道", "(24.2,120.5,24.3,120.605)", "(24.12,120.58,24.22,120.72)"
BLUE = [("B1 臺中港", "臨港路", "中橫一路", _WB, None), ("B2 梧棲國小", _TB, "文化路", _WB, ("ele", "梧棲國小")), ("B3 童綜合醫院", _TB, "文華街", _WB, None), ("B4 沙鹿車站", None, None, _WB, ("tra", "沙鹿")),
        ("B5 竹林國小", _TB, "七賢路", _WB, ("ele", "竹林國小")), ("B6 靜宜大學", _TB, "英才路", _WB, ("uni", "靜宜大學")), ("B7 弘光科大", None, None, _WB, ("uni", "弘光科技大學")), ("B8 正英路口", _TB, "正英路", _WB, None),
        ("B9 東海街口", _TB, "東海街", _EB, None), ("B10 東海大學/臺中榮總", _TB, "東大路", _EB, ("uni", "東海大學附屬高中")), ("B11 澄清醫院", _TB, "福康路", _EB, None), ("B12 中港轉運站", _TB, "安和路", _EB, None),
        ("B13 秋紅谷", None, None, _EB, ("park", "秋紅谷廣場")), ("B14 市政府", _TB, "文心路", _EB, ("mrt", "市政府")), ("B15 忠明國小", _TB, "忠明路", _EB, ("ele", "忠明國小")), ("B16 科博館綠園道", _TB, "館前路", _EB, None),
        ("B17 茄苳公園", _TB, "日興街", _EB, ("park", "茄苳公園")), ("B18 第二市場", _TB, "興中街", _EB, None), ("B19 臺中車站", "新民街", "大智北路", _EB, ("tra", "臺中")), ("B20 帝國糖廠", "進德路", "樂業一路", _EB, ("mall", "Mitsui Shopping Park LaLaport 台中"))]
# 預計時程(2026-12-27 查:數位時代 2026/12、遠見城市學、房感;工期常延後)
MRC_YEAR = [(r"[臺台]中.*藍線", "預估 2036 年全線通車"), (r"萬大|中和.*樹林", "第一期預計 2027 年底完工"), (r"環狀線", "預計 2031 年完工"), (r"汐東|汐止", "預計 2032 年完工"), (r"基隆", "預計 2033 年完工"),
            (r"三鶯|八德", "預計 2034 年完工")]


def _opq(q, tries=2, to=240):
    """Overpass 查詢 → elements;失敗回傳 None"""
    from urllib.parse import urlencode
    for srv in POI_SRV * tries:
        try:
            rq = urllib.request.Request(srv, data=urlencode({"data": f"[out:json][timeout:180];{q}"}).encode(), headers={**UA, "Accept": "application/json, */*"})
            return json.loads(urllib.request.urlopen(rq, timeout=to).read())["elements"]
        except Exception as e:
            say(f"  [house] 周邊設施 {srv.split('/')[2]} 失敗:{e}")
            time.sleep(6)
    return None


def _area(e):
    """OSM 面(way / multipolygon 外環)→ 平方公尺;不是面就回傳 None"""
    import math

    def ring(g):
        if len(g) < 4 or g[0] != g[-1]:
            return 0
        k = 111320 * math.cos(math.radians(g[0][0]))
        return abs(sum((b[1] - g[0][1]) * (a[0] - g[0][0]) - (a[1] - g[0][1]) * (b[0] - g[0][0]) for a, b in zip(g, g[1:]))) * k * 110950 / 2
    pt = lambda m: [(x["lat"], x["lon"]) for x in m.get("geometry") or [] if x]
    if e.get("type") == "way":
        return round(ring(pt(e))) or None
    t = 0
    for role, sg in (("outer", 1), ("inner", -1)):
        L = [g for m in e.get("members") or [] if m.get("type") == "way" and (m.get("role") or "outer") == role and len(g := pt(m)) > 1]
        while L:                                              # 外環常分成好幾段,接起來
            g, hit = L.pop(), True
            while hit and g[0] != g[-1]:
                hit = False
                for i, h in enumerate(L):
                    if h[0] == g[-1] or h[-1] == g[-1]:
                        g += (h if h[0] == g[-1] else h[::-1])[1:]
                        L.pop(i)
                        hit = True
                        break
            t += sg * ring(g)
    return round(t) if t > 0 else None


def _dist_m(a, b, c, d):
    import math
    return math.hypot((b - d) * 111320 * math.cos(math.radians(a)), (a - c) * 110950)


def _mrc_info(line):
    y = next((t for r, t in MRC_YEAR if re.search(r, line)), "")
    return line + ("・" + y if y else "")


def _blue_fallback(P, live=True):
    """台中藍線 → [[緯*1e5, 經*1e5, 站名, 說明]]"""
    out = []
    for nm, r1, r2, bx, lm in BLUE:
        p, ap = None, ""
        if live and r1:
            z = _opq(f'way["highway"]["name"~"^{r1}"]{bx}->.a;way["highway"]["name"~"^{r2}"]{bx}->.b;node(w.a)(w.b);out;', 1, 60) or []
            time.sleep(1.5)
            if z:
                la, lo = _median([e["lat"] for e in z]), _median([e["lon"] for e in z])
                if max(_dist_m(la, lo, e["lat"], e["lon"]) for e in z) < 500:
                    p = la, lo
        if not p and lm:
            z = [x for x in P.get(lm[0], []) if x[2] == lm[1] and 2410000 < x[0] < 2430000]
            if z:
                p, ap = (z[0][0] / 1e5, z[0][1] / 1e5), "・位置用附近地標估的"
        if p:
            out.append([round(p[0] * 1e5), round(p[1] * 1e5), nm + "(暫名)", _mrc_info("台中捷運藍線") + ap])
    return out


def _fetch_mrc(P):
    """興建中的捷運、輕軌車站(OpenStreetMap construction:railway=station)+ 最近的興建中路線名稱"""
    st = _opq(f'(nwr["construction:railway"~"^(station|halt|tram_stop)$"]{POI_BOX};nwr["railway"="construction"]["construction"~"^(station|halt)$"]{POI_BOX};);out tags center;')
    ln = _opq(f'way["railway"="construction"]{POI_BOX};out tags geom;')
    if st is None:
        return None
    L = []
    for w in ln or []:
        t = w.get("tags") or {}
        n = t.get("name:zh-Hant") or t.get("name:zh") or t.get("name") or ""
        k = (t.get("construction") or "") + (t.get("construction:railway") or "")
        if n:
            L += [(x["lat"], x["lon"], n, k) for x in w.get("geometry") or [] if x]
    out = []
    for e in st:
        t, c = e.get("tags") or {}, e.get("center") or e
        n = (t.get("name:zh-Hant") or t.get("name:zh") or t.get("name") or "").strip()
        if not n or not c.get("lat"):
            continue
        a = min(((_dist_m(c["lat"], c["lon"], x[0], x[1]), x) for x in L), key=lambda z: z[0], default=(9e9, None))
        line = a[1][2] if a[0] < 400 else t.get("line") or t.get("network") or ""
        txt = line + (t.get("network") or "") + (t.get("operator") or "") + (t.get("station") or "") + (t.get("construction:station") or "") + n + (a[1][3] if a[0] < 400 else "")
        if not re.search(r"捷運|輕軌|subway|light_rail|monorail", txt) or re.search(r"[臺台]鐵|鐵路地下化|高鐵", line + (t.get("network") or "")):
            continue
        if any(x[2].rstrip("站") == n.rstrip("站") and _dist_m(c["lat"], c["lon"], x[0] / 1e5, x[1] / 1e5) < 300 for x in P.get("mrt", [])):
            continue                                          # 已經通車
        out.append([round(c["lat"] * 1e5), round(c["lon"] * 1e5), n, _mrc_info(line or "興建中捷運")])
    say(f"  [house] 興建中捷運:OpenStreetMap {len(out)} 站 " + "、".join(sorted({x[3].split('・')[0] for x in out}))[:300])
    b = [x for x in _blue_fallback(P) if not any(_dist_m(x[0] / 1e5, x[1] / 1e5, y[0] / 1e5, y[1] / 1e5) < 600 for y in out)]
    say(f"  [house] 台中藍線補 {len(b)} 站:" + "、".join(x[2] for x in b))
    return out + b


_SPT = r"(運動場|體育場|田徑場|棒球場|足球場|運動公園|體育公園|體育園區)"


def _civ_ok(k, n):
    """地圖上名稱含這些字的東西很雜(郵箱、公車路線、社區大樓、校內設施),只留真的場館;回傳整理過的名稱,不要的回傳空字串"""
    n = n.strip()
    if re.search(r"i郵箱|郵局|[((][往返]|轉運站|出口|停車|門市|預約制|計畫中|規劃|BOT|使用|整修|飲料|飲水", n):
        return ""
    if k == "dom":
        return n if re.fullmatch(r"[臺台]北小巨蛋|[臺台]北大巨蛋|高雄巨蛋|[臺台]中巨蛋|苗栗巨蛋體育館|桃園市立.*體育館.*|花蓮縣立體育場.*巨蛋.*", n) else ""
    if k == "nsc":
        n = re.sub(r"(新建|興建|建設)工程$", "", n)
        return n if n.endswith("運動中心") and not re.search(r"籃球|羽球|網球", n) else ""
    if k == "cul":
        n = n.split(" - ")[0]
        return "" if n == "文化中心" or not re.search(r"文化中心$|文化中心[((]", n) or re.search(r"圖書館|日本|蒙藏|青年|學會|玄奘|波尼法|視聽", n) else n
    if k == "art":
        return "" if n == "美術館" or re.search(r"私人|佛光緣|寺|學會|雄崗|生活科技", n) else n
    if k == "spt":
        if re.search(r"看台|看臺|[東西南北]門$|牛肉|營地|休息室|跑道|聖火|觀景|漆彈|寵物|動物|二樓|國防|中油|台糖|校區|高工|高中|家商|元智|北大|高大|台大|醫大|普門|虎尾人|酷比|射箭|越野|原中山|社區|[籃雨]球場|景觀工程|_|＿", n):
            return ""
        if re.fullmatch(r"(D |PU|400公尺|第[一二三]|新|簡易|綜合|多功能|多用途|小型|室外|半戶外|極限|美式|空中|五人|五人制|人工草皮五人制|多功能草皮|足球|兒童|里民|河堤|河濱)?" + _SPT + r".{0,9}", n):
            return ""
        return re.sub(r"建築工程$", "", n)
    if k == "lib":
        if not re.search(r"圖書館|分館$|閱覽室$", n) or re.search(r"^(新|總|一樓|資訊|社區|宿舍/)?圖書館|^社區圖書|大樓|校區|高[中工商]|女中|附中|科大|高大|應大|師大|醫|法院|總統|立法院|氣象|所圖書館|院區|會館|宮|廟|殿|寺|佛|蓮社|般若|菩提|琉璃光|[((]|聯合|LAB|Lightbox|;|貓|失眠|青鳥|玩具|太陽|私立|中石化|代辦|視聽|科圖書", n):
            return ""
        if re.search(r"紀念圖書館", n) and not re.search(r"李科永|王貫英", n):
            return ""
        return "" if re.search(r"^(逢甲|達賢|玉崗|郭廷以|傅斯年|蓋夏|明善|深波|永平|湖畔|林森|海洋|百忍|曾老吸|周氏|賈宓|葳格|藝耀|金臻|聰畬|蘭恩|右任|王趁|松月|泰美|加由|許石音樂|上天里|修齊)", n) else n
    return n


# 剛啟用、地圖還沒收錄的場館。地圖補上同名的之後,這裡的會自動不用
NEW_POI = [("lib", "羅布森圖書館", "羅布森", 24.12954, 120.64134, "2026/12/23 啟用・位置用門口路口估的")]      # 南屯區永春東一路 588 號(永春東一路、文心南七路口);中央社、TVBS 2026/12/23~24


def _new_poi(P):
    for k, n, w, a, b, t in NEW_POI:
        if k in P and not any(w in x[2] for x in P[k]):
            P[k].append([round(a * 1e5), round(b * 1e5), n, t])
    return P


def _civ_clean(P):
    for k in CIV:
        if k in P:
            P[k] = [[x[0], x[1], n, *(x[3:] or (["興建中"] if re.search(r"工程$", x[2]) else []))] for x in P[k] if (n := _civ_ok(k, x[2]))]
    return P


def _civ_fix(P, live=True):
    """運動公園也算運動場;名稱裡沒有「巨蛋」的巨蛋、還沒畫進地圖的台中巨蛋補上"""
    have = {x[2] for x in P.get("spt", [])}
    P["spt"] = P.get("spt", []) + [x[:3] for x in P.get("park", []) if re.search(r"運動公園|體育公園|體育園區", x[2]) and x[2] not in have]
    if live and not any("中" in x[2] and 2410000 < x[0] < 2430000 and 12060000 < x[1] < 12075000 for x in P.get("dom", [])):
        z = _opq(f'way["highway"]["name"="榮德路"]{_EB}->.a;way["highway"]["name"~"^崇德十九路"]{_EB}->.b;node(w.a)(w.b);out;', 1, 60) or []
        if z:                                                 # 基地在環中路、榮德路、崇德十九路、同榮東路之間(市府、房感 2026/10)
            P.setdefault("dom", []).append([round(_median([e["lat"] for e in z]) * 1e5), round(_median([e["lon"] for e in z]) * 1e5), "台中巨蛋", "興建中,預計 2030 年完工・位置用附近路口估的"])
    for x in P.get("dom", []):
        if len(x) > 3 and x[3] == "興建中" and "中" in x[2] and 2410000 < x[0] < 2430000:
            x[3] = "興建中,預計 2030 年完工"
    return P


def fetch_poi():
    """OpenStreetMap 周邊設施 → data/house_poi.json {"d":日期, "p":{類別:[[緯度*1e5, 經度*1e5, 名稱]]}};25 天更新一次"""
    from urllib.parse import urlencode
    p = os.path.join(D, "house_poi.json")
    old = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {"d": "", "p": {}, "src": {}}
    now = datetime.now(TW)
    fresh = old["d"] and old.get("v") == 2 and not set(old.get("miss") or []) - {"lib", "civ"} and (now - datetime.strptime(old["d"], "%Y-%m-%d").replace(tzinfo=TW)).days < 25
    if fresh and old.get("civ"):
        return
    todo = [c for c in POI_Q if c in ("lib", "civ")] if fresh else list(POI_Q)      # 資料還新,只補新增的圖書館、運動、藝文類
    P, miss = dict(old["p"]), []
    for cat, q in ((c, POI_Q[c]) for c in todo):
        got = None
        for srv in POI_SRV * 2:
            try:
                rq = urllib.request.Request(srv, data=urlencode({"data": f"[out:json][timeout:180];{q}{POI_BOX};out tags {'geom' if cat == 'park' else 'center'};"}).encode(), headers={**UA, "Accept": "application/json, */*"})
                got = json.loads(urllib.request.urlopen(rq, timeout=240).read())["elements"]
                if got:
                    break
            except Exception as e:
                say(f"  [house] 周邊設施 {cat} {srv.split('/')[2]} 失敗:{e}")
                time.sleep(8)
        if not got:
            miss.append(cat)
            continue
        new = {}
        for e in got:
            c = e.get("center") or e
            if e.get("bounds"):
                z = e["bounds"]
                c = {"lat": (z["minlat"] + z["maxlat"]) / 2, "lon": (z["minlon"] + z["maxlon"]) / 2}
            k = _poi_kind(cat, e.get("tags") or {})
            if k and c.get("lat"):
                ar = _area(e) if cat == "park" else None
                new.setdefault(k[0], {})[round(c["lat"] * 1e5), round(c["lon"] * 1e5)] = [k[1]] + ([ar] if ar else [k[2]] if len(k) > 2 and k[2] else [])
        P.update({k: [[a, b, *n] for (a, b), n in v.items()] for k, v in new.items()})
        time.sleep(3)
    if "lib" not in miss and "civ" not in miss:
        P = _civ_fix(P)
    mc = P.get("mrc", []) if fresh else _fetch_mrc(P)
    if mc is None:
        miss.append("mrc")
    else:
        P["mrc"] = mc
    if P:
        json.dump({"d": old["d"] if fresh else f"{now:%Y-%m-%d}", "v": 2, "civ": int("lib" not in miss and "civ" not in miss), "p": P, "miss": miss}, open(p, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    say("  [house] 周邊設施:" + " ".join(f"{k}{len(v)}" for k, v in P.items()) + (f";沒抓到 {miss}" if miss else ""))


# 政府檔案匯出時,Big5 沒有的字會變成「?」。這裡只放查得到出處的正確案名:(縣市, 原始案名) → 案名
NAME_FIX = {("臺中市", "勝美?上安"): "勝美上安", ("臺中市", "鉅陞大?"): "鉅陞大藴", ("臺中市", "國雄無?"): "國雄無双", ("臺中市", "?楓"): "秴楓",
            ("臺中市", "鼎泰上?"): "鼎泰上珹", ("臺中市", "聯?馨"): "聯悦馨", ("臺中市", "華固豐?"): "華固豐滙", ("臺中市", "華固頂?"): "華固頂滙",
            ("臺南市", "國城?實"): "國城寳實", ("臺南市", "?讀耶魯"): "悦讀耶魯", ("新竹縣", "森?"): "森藴", ("臺北市", "衡?"): "衡岄", ("高雄市", "中山鉑?"): "中山鉑悦",
            # 2026-12-28 查 591、樂居、臺北市地政局契約書(建商、戶數、地點都對得上)
            ("新北市", "寶亞鴻公?"): "寶亞鴻公舘", ("新北市", "寶亞世界公?"): "寶亞世界公舘", ("新北市", "初見?未來"): "初見・未來", ("臺北市", "達麗河?"): "達麗河藴", ("新竹縣", "新祐京?"): "新祐京壐", ("臺北市", "崧?"): "崧喆", ("臺北市", "成華織心?"): "成華織心画", ("桃園市", "?讀伊頓"): "悦讀伊頓", ("桃園市", "鵬躍?"): "鵬躍瀞", ("新北市", "合康世紀?"): "合康世紀滙", ("桃園市", "京澄卓?"): "京澄卓閲", ("苗栗縣", "誠佳?學"): "誠佳喆學", ("新竹市", "竹慶?見"): "竹慶嶾見", ("臺北市", "漢皇城?"): "漢皇城双", ("新北市", "宏道仁?"): "宏道仁滙", ("臺北市", "睿泰?"): "睿泰絵", ("臺北市", "首泰大?"): "首泰大喆", ("臺北市", "松江.桓?"): "松江.桓榀", ("臺北市", "敦南詠?"): "敦南詠楽"}      # 出處:591、樂居、工商時報、聯合報(2026-12-27 查)


def _qre(n):
    """有「?」的案名 → 比對用樣式(? 當作任一個字);看得出來的字不到 2 個就不比"""
    t = re.sub(r"\s+", "", n)
    return re.compile("".join("." if x in "?？" else re.escape(x) for x in t)) if len(re.sub(r"[?？\W]", "", t)) >= 2 else None


def _name(c, n, other=""):
    """顯示用案名:先查更正表,再用另一份政府檔補「?」,還是缺的字用 □"""
    n = NAME_FIX.get((c, n)) or n
    n = n.replace("\uf6e2", "·")
    n = re.sub(r"(?<=\s)[?？](?=\s)", "·", n)
    o = (other or "").replace("\uf6e2", "·")
    if re.search(r"[?？]", n) and o:
        a, b = re.sub(r"\s+", "", n), re.sub(r"\s+", "", o)
        q = _qre(a)
        if len(a) == len(b) and (q and q.fullmatch(b) or re.search(r"[?？]", b) and all(x == y or x in "?？" or y in "?？" for x, y in zip(a, b))):
            n = "".join(y if x in "?？" else x for x, y in zip(a, b))
    return re.sub(r"[?？]", "□", n)


# 實價登錄打錯字、同區只有這一案對得上的(看字形或讀音就知道是同一案,2026-12-28 逐一看過)
ALIAS = {("后里區", "輕嵩美光2"): "輕崧美光2", ("新莊區", "大亮攸熙 YOSHI"): "大亮攸煦YOSHI", ("桃園區", "匯聚-末央區"): "匯聚-未央區",
         ("八德區", "吉富樸苑"): "吉富璞苑", ("苑裡鎮", "院裡墅"): "苑裡墅"}
_CV = str.maketrans("悦褔藴滙寳双", "悅福蘊匯寶雙")
_CN = {x: i for i, x in enumerate("〇一二三四五六七八九")}


def _can(t):
    """案名的比對用寫法:去掉空白標點和「建設、開發、公司」這類字,異體字、第二期/2期/NO.2 統一。寫法不同但其實同名的,會變成一樣"""
    t = _norm(t).translate(_CV)
    t = re.sub(r"[一二三四五六七八九]?十[一二三四五六七八九]?|[一二三四五六七八九]", lambda m: str((lambda a, x, b: (_CN.get(a, 1) * 10 if x else 0) + _CN.get(b if x else a, 0))(*m[0].partition("十"))), t)
    t = re.sub(r"第?(\d+)期", r"\1", re.sub(r"n[o0](?=\d)", "", t))
    t = re.sub(r"(?<=[^a-z])ii$", "2", t)
    return re.sub(r"股份|有限|公司|建設|開發", "", t) or t


def _same(d, n, r):
    """成交資料的案名 n 和備查列 r 是不是同一個名字(寫法不同、缺字、前面多了建商名都算);只是互相包含的不算,可能是不同棟或不同期"""
    a, b = _can(ALIAS.get((d, n), n)), _can(r[1])
    if a == b or (re.search(r"[?？]", n) and (q := _qre(n)) and q.fullmatch(re.sub(r"\s+", "", r[1]))) or (re.search(r"[?？]", r[1]) and (q := _qre(r[1])) and q.fullmatch(re.sub(r"\s+", "", n))):
        return True
    x, y = sorted((a, b), key=len)
    return len(x) >= 2 and x != y and y.endswith(x) and len(y) - len(x) >= 2 and y[:-len(x)] in _norm(r[2])


def _matcher(rows):
    """建案名 → 備查列。先比同區同名,再比全縣唯一同名,再比同區換寫法後同名,最後同區只有一案互相包含"""
    ix, ix2 = {}, {}
    for r in sorted(rows, key=lambda r: r[4]):
        k = _norm(r[1])
        ix[r[0], k] = r
        ix2.setdefault(k, {})[r[0]] = r

    def f(d, n):
        k = _norm(n)
        r = ix.get((d, k)) or (next(iter(ix2[k].values())) if len(ix2.get(k, {})) == 1 else None)
        if not r:                                               # 寫法不同、錯字、前面多了建商名
            z = [y for (a, _), y in ix.items() if a == d and _same(d, n, y)]
            r = z[0] if len(z) == 1 else None
        if not r and len(k) >= 3:
            z = [y for (a, x), y in ix.items() if a == d and len(x) >= 3 and (x in k or k in x)]
            r = z[0] if len(z) == 1 else None
        if not r and re.search(r"[?？]", n) and (q := _qre(n)):          # 缺字:? 當任一個字,同區只有一案符合才算
            z = [y for (a, _), y in ix.items() if a == d and q.fullmatch(re.sub(r"\s+", "", y[1]))]
            r = z[0] if len(z) == 1 else None
        return r
    return f


def _uid(c, r):
    """備查編號;政府檔案約四成沒填,用 縣市+區+案名 代替"""
    return r[5] or f"{c}{r[0]}{_norm(r[1])}"


def _lot(t):
    m = re.match(r"\s*(.+?段(?:.{1,3}小段)?)\s*0*(\d+(?:-\d+)?)\s*地?號?", t or "")
    return (m.group(1).split("區")[-1] if "區" in m.group(1)[:4] else m.group(1), re.sub(r"-0+$", "", m.group(2))) if m else None


def _road(t):
    """坐落街道 → 路名(含段)"""
    t = re.sub(r"^.*?[縣市].{1,3}[鄉鎮市區]", "", (t or "").strip())
    t = re.sub(r"^.{1,4}[村里](?:\d+鄰)?", "", t)
    m = re.match(r"(.{1,8}?(?:路|街|大道)(?:[一二三四五六七八九十]段)?)", t)
    return m.group(1) if m else None


def _in_tw(a, b):
    return 21.8 < a < 26.5 and 118 < b < 122.2


def _roads(t):
    """坐落街道裡寫到的路名 → [[可能寫法]];「文心南七路和豐偉路」→ [[文心南七路], [和豐偉路, 豐偉路]]"""
    t = re.sub(r"^.*?[縣市].{1,3}[鄉鎮市區]", "", (t or "").strip())
    t = re.sub(r"(?<=[路街道段])口", " ", t)
    o = []
    for x in re.split(r"[^\u4e00-\u9fff0-9A-Za-z]+|vs|VS|交叉|交會|旁|對面|附近", t):
        for m in re.finditer(r"[\u4e00-\u9fff]{1,9}?(?:路|街|大道)(?:[一二三四五六七八九十]段)?", x):
            v = [m[0]]
            for _ in range(2):
                if re.match(r"[和與及近臨跟、]|.{1,3}里", v[-1]) and len(w := re.sub(r"^([和與及近臨跟]|.{1,3}里)", "", v[-1])) >= 2:
                    v.append(w)
            if v[-1] not in [z[-1] for z in o]:
                o.append(v)
    return o


def _cross(E, A, B, near):
    """OSM 道路(含節點座標)裡 A 路和 B 路的共同節點 → 離 near 最近那一組的中心;沒有或散太開就回傳 None"""
    ok = lambda n, V: any(n == v or n.startswith(v) and re.fullmatch(r"[一二三四五六七八九十]段", n[len(v):]) for v in V)
    p, na, nb = {}, set(), set()
    for e in E:
        n = (e.get("tags") or {}).get("name", "").replace("台", "臺")
        a, b = ok(n, [v.replace("台", "臺") for v in A]), ok(n, [v.replace("台", "臺") for v in B])
        if a or b:
            for k, g in zip(e.get("nodes") or [], e.get("geometry") or []):
                if g:
                    p[k] = (g["lat"], g["lon"])
                    a and na.add(k)
                    b and nb.add(k)
    z = [p[k] for k in na & nb]
    if not z:
        return None
    d = lambda x, y: (((x[0] - y[0]) * 111) ** 2 + ((x[1] - y[1]) * 101) ** 2) ** .5       # 公里
    c = min(z, key=lambda x: d(x, near))
    g = [x for x in z if d(x, c) < .15]
    return (sum(x[0] for x in g) / len(g), sum(x[1] for x in g) / len(g)) if d(c, near) < 6 else None


def _fix_cross(geo, case, limit=600):
    """只查到路名(整條路的中間點)的案子,備查有寫兩條路的 → 改用路口。精度 3;查過的加記號,不重查"""
    t0, n = time.time(), 0
    for c, v in case.items():
        L = [(i, w[0], w[1]) for r in v if len(r) >= 8 and (g := geo.get(i := _uid(c, r))) and g[2] == 2 and len(g) < 6 and len(w := _roads(r[6])) >= 2]
        if not L:
            continue
        y = sorted(geo[i][0] for r in v if len(r) >= 8 and (i := _uid(c, r)) in geo and geo[i][2])
        x = sorted(geo[i][1] for r in v if len(r) >= 8 and (i := _uid(c, r)) in geo and geo[i][2])
        bb = f"({y[len(y) // 50] - .03:.3f},{x[len(x) // 50] - .03:.3f},{y[-1 - len(y) // 50] + .03:.3f},{x[-1 - len(x) // 50] + .03:.3f})"
        for k in range(0, len(L), 25):
            if time.time() - t0 > limit:
                break
            g = L[k:k + 25]
            nm = sorted({re.sub(r"[一二三四五六七八九十]段$", "", w).replace("台灣", ".灣").replace("臺灣", ".灣") for _, a, b in g for w in a + b})
            E = _opq(f'way["highway"]["name"~"^({"|".join(nm)})"]{bb};out body geom;', 1, 150)
            time.sleep(3)
            if E is None:
                continue
            for i, a, b in g:
                q = _cross(E, a, b, geo[i][:2])
                geo[i] = ([round(q[0], 5), round(q[1], 5), 3] if q else geo[i][:3]) + [geo[i][3], 1, 1]
                n += bool(q)
    say(f"  [house] 建案定位:改用路口 {n} 案")


def fetch_geo(limit=2700):
    """備查建案(先查有成交的,再查近一年新推的,最後補舊案)→ 座標 data/house_geo.json {備查編號: [緯度, 經度, 精度 1 地號 / 2 路名 / 0 查不到, 查詢日]}"""
    from urllib.parse import quote
    ld = lambda f: json.load(open(os.path.join(D, f), encoding="utf-8")) if os.path.exists(os.path.join(D, f)) else {}
    case, pres, geo = ld("house_case.json"), ld("house_presale.json"), ld("house_geo.json")
    today = datetime.now(TW)
    fresh = lambda g: g and (g[2] == 1 or len(g) >= 5 and g[2] or len(g) >= 5 and (today - datetime.strptime(g[3], "%Y-%m-%d").replace(tzinfo=TW)).days < 60)
    todo = {}
    for c, a in (pres.get("proj") or {}).items():
        if c not in case:
            continue
        f = _matcher(case[c])
        for d, dd in a.items():
            for n, v in dd.items():
                r = f(d, n)
                if r and len(r) >= 8 and not fresh(geo.get(_uid(c, r))):
                    x = todo.setdefault(_uid(c, r), [c, r, 0])
                    x[2] += sum(q[0] for q in v.values())
    L = sorted(todo.items(), key=lambda x: (x[1][0] not in SIX, -x[1][2]))
    last = max((r[4] for v in case.values() for r in v), default="2000-01-01")
    yr = f"{int(last[:4]) - 1}{last[4:]}"
    M = [(i, [c, r, 0]) for c, v in case.items() for r in v if len(r) >= 8 and (i := _uid(c, r)) not in todo and not fresh(geo.get(i))]
    M.sort(key=lambda x: (x[1][1][4] <= yr, _builder(x[1][1][2]) not in GROUP_OF, x[1][0] not in SIX, [-ord(z) for z in x[1][1][4]]))
    L += list(dict(M).items())
    save = lambda: json.dump(geo, open(os.path.join(D, "house_geo.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    if not L:
        _fix_cross(geo, case)
        save()
        return
    say(f"  [house] 建案定位:要查 {len(L)} 案")
    t0, d8, n1, n2, shown = time.time(), f"{today:%Y-%m-%d}", 0, 0, False
    # 1. 地號
    B = [(i, c, r, l) for i, (c, r, _) in L if len(geo.get(i) or []) < 5 and (l := _lot(r[7]))]
    bad = 0
    for k in range(0, len(B), 10):
        if time.time() - t0 > limit / 2 or bad >= 5:
            break
        g = B[k:k + 10]
        b = _get("https://twland.ronny.tw/index/search?" + "&".join(f"lands[]={quote(c)},{quote(l[0])},{l[1]}" for _, c, _, l in g), 1)
        time.sleep(1)
        try:
            fs = json.loads(b)["features"]
        except Exception:
            bad += 1
            continue
        bad = 0
        if fs and not shown:
            shown = True
            say(f"  [house] 地號服務欄位:{ {k: v for k, v in fs[0].get('properties', {}).items()} }"[:400])
        for f in fs:
            pr = f.get("properties") or {}
            lon, lat, town = pr.get("xcenter"), pr.get("ycenter"), str(pr.get("鄉鎮") or "")
            if not lon or not lat or not _in_tw(float(lat), float(lon)):
                continue
            q = str(pr.get("query") or "")
            for i, c, r, l in g:                                                # 服務會把原查詢字串放在 query,用它對回建案
                if q == f"{c},{l[0]},{l[1]}" and (not town or r[0][:2] in town) and (geo.get(i) or [0, 0, 0])[2] != 1:
                    geo[i] = [round(float(lat), 5), round(float(lon), 5), 1, d8, 1]
                    n1 += 1
        for i, *_ in g:                                                         # 記下已用地號查過,下次不重查
            if geo.get(i, [0, 0, 0])[2] != 1:
                x = (geo.get(i) or [0, 0, 0, "2000-01-01"])[:4]
                geo[i] = x + [1]
    save()
    # 2. 路名(OpenStreetMap,每秒最多一次)
    cache, bad = {}, 0
    for i, (c, r, _) in L:
        if (geo.get(i) or [0, 0, 0])[2] or fresh(geo.get(i)):
            continue
        if time.time() - t0 > limit or bad >= 8:
            break
        rd = _road(r[6])
        if not rd:
            geo[i] = [0, 0, 0, d8, 1]
            continue
        key = (c, r[0], rd)
        if key not in cache:
            b = _get("https://nominatim.openstreetmap.org/search?format=jsonv2&limit=5&countrycodes=tw&accept-language=zh-TW&q=" + quote(f"{rd}, {r[0]}, {c}"), 1)
            time.sleep(1.1)
            try:
                z = [x for x in json.loads(b) if r[0] in x.get("display_name", "")]
                cache[key] = (float(z[0]["lat"]), float(z[0]["lon"])) if z else None
                bad = 0
            except Exception:
                bad += 1
                continue
        x = cache[key]
        if x and _in_tw(*x):
            geo[i] = [round(x[0], 5), round(x[1], 5), 2, d8, 1]
            n2 += 1
        else:
            geo[i] = [0, 0, 0, d8, 1]
    save()
    try:
        _fix_cross(geo, case)
    except Exception as e:
        say(f"  [house] 路口定位失敗,沿用路名:{e!r}")
    save()
    say(f"  [house] 建案定位:地號 {n1} 案、路名 {n2} 案,累計有座標 {sum(1 for g in geo.values() if g[2])} 案")


def _pipe(what):
    """即將完工建案資料庫(pipe.py + pipeline.csv);檔案沒上傳或出錯都不影響這一頁"""
    try:
        import pipe
        return getattr(pipe, what)(sys.modules[__name__])
    except Exception as e:
        say(f"  [house] 即將完工資料庫 {what} 失敗(不影響網頁): {e!r}")
        return ""


def fetch_lic():
    _pipe("fetch")


def fetch():
    for f in (fetch_volume, fetch_rate, fetch_dist, fetch_case, fetch_poi, fetch_geo, fetch_broker, fetch_union, fetch_lic):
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


def _rate_q(rate):
    """月利率 → 每季平均(三個月都有才算)與「比一年前」差(百分點)。回傳 {季:[平均, 差]}"""
    g = {}
    for ym, v in rate:
        g.setdefault(f"{ym[:4]}Q{(int(ym[5:]) - 1) // 3 + 1}", []).append(v)
    av = {q: sum(v) / 3 for q, v in g.items() if len(v) == 3}
    return {q: [round(v, 3), None if (p := av.get(f"{int(q[:4]) - 1}{q[4:]}")) is None else round(v - p, 3)] for q, v in av.items()}


RATE_LOW = -0.05          # 比一年前低 0.05 個百分點以上才標記(差太小不算;央行降息一次通常 0.125)


def _old_price(cities):
    """實價登錄 屋齡 3 年以上中古屋單價中位數(萬/坪),各縣市每季 → (季清單, {縣市:[...]})"""
    p = os.path.join(D, "house_dist_raw.json")
    if not os.path.exists(p):
        return [], {}
    raw = json.load(open(p, encoding="utf-8"))
    h = {c: {f"{int(k.split('S')[0]) + 1911}Q{k[-1]}": v[3] for k, v in raw[c].get("_全", {}).items() if len(v) >= 5 and v[3]}
         for c in cities if c in raw}
    qs = sorted({q for v in h.values() for q in v})
    return qs, {c: [v.get(q) for q in qs] for c, v in h.items() if v}


SINYI = {2007: 55.66, 2008: 55.33, 2009: 65.1, 2010: 75.41, 2011: 82.77, 2012: 90.79, 2013: 104.5, 2014: 106.71, 2015: 102.35, 2016: 101.04, 2017: 102.83, 2018: 104.74,
         2019: 108.13, 2020: 115.16, 2021: 132, 2022: 142.06, 2023: 153.44, 2024: 169.46, 2025: 163.29}      # 信義房價指數 全國 Q4
BROKER_Q = [      # 不動產經紀業備查家數(仲介+代銷),每季底 2007Q1~2020Q3;內政統計月報 4.11,之後停更
            3581, 3731, 3859, 3870, 3962, 4040, 4137, 4102, 4008, 4017, 4101, 4164,
            4291, 4505, 4700, 4845, 5015, 5207, 5351, 5435, 5459, 5566, 5670, 5748,
            5830, 6023, 6231, 6413, 6528, 6688, 6799, 6865, 6880, 6957, 6922, 6800,
            6663, 6577, 6498, 6426, 6326, 6309, 6317, 6324, 6324, 6355, 6412, 6422,
            6470, 6532, 6606, 6713, 6775, 6860, 7052,
]
TURN = 1.0                # 年增 1% 以上才算由減轉增(差太小不算)
UNION_NEW = ("嘉義縣", "澎湖縣", "金門縣")      # 中途才加入全聯會,算增減時排除,避免灌水


def fetch_broker():
    """內政統計月報 4.11 不動產經紀業統計(.ods = zip+XML)→ data/house_raw/m4-11.csv。先存原始表,確認格式後再接每季數字"""
    import zipfile, re
    import xml.etree.ElementTree as ET
    b = _get("https://ws.moi.gov.tw/001/Upload/OldFile/site_stuff/321/1/month/m4-11.ods", 2)
    if not b or not b.startswith(b"PK"):
        say("  [house] 房仲月報 m4-11.ods 下載不到" + ("" if not b else f" {b[:80]!r}"))
        return
    root = ET.fromstring(zipfile.ZipFile(io.BytesIO(b)).read("content.xml"))
    T = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
    out = []
    for tb in root.iter(T + "table"):
        out.append(["#表", tb.get(T + "name") or ""])
        for tr in tb.iter(T + "table-row"):
            r = []
            for td in tr:
                if td.tag not in (T + "table-cell", T + "covered-table-cell"):
                    continue
                r += [re.sub(r"\s+", " ", "".join(td.itertext())).strip()] * min(int(td.get(T + "number-columns-repeated") or 1), 40)
            while r and not r[-1]:
                r.pop()
            if r:
                out.append(r)
    os.makedirs(RAW, exist_ok=True)
    with open(os.path.join(RAW, "m4-11.csv"), "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(out)
    say(f"  [house] 房仲月報 {len(out)} 列,末 3 列:{out[-3:]}")


def _sheet_rows(b, ext):
    """xls / xlsx → [[儲存格文字]](所有工作表,第一欄前面加工作表名稱列)"""
    out = []
    cell = lambda v: "" if v is None else str(int(v)) if isinstance(v, float) and v == int(v) else str(v).strip()
    if b[:2] == b"PK":
        import openpyxl
        for ws in openpyxl.load_workbook(io.BytesIO(b), data_only=True).worksheets:
            out.append(["#表", ws.title])
            out += [[cell(v) for v in r] for r in ws.iter_rows(values_only=True)]
    else:
        import xlrd
        for ws in xlrd.open_workbook(file_contents=b).sheets():
            out.append(["#表", ws.name])
            out += [[cell(v) for v in ws.row_values(i)] for i in range(ws.nrows)]
    for r in out:
        while r and not r[-1]:
            r.pop()
    return [r for r in out if r]


def fetch_union(limit=900):
    """房仲全聯會「各公會不動產經紀業會員家數消長統計表」每月一檔(2014/12 起)→ data/house_union.json {西元年月: [[列]]}。
    已抓過的月份跳過;每次最多跑 limit 秒,沒抓完下次接著抓"""
    import re, subprocess
    page = "https://www.taiwanhouse.org.tw/a/blogs/show/3092709"
    b = _get(page, 2)
    if not b:
        return
    t = b.decode("utf-8", "replace")
    links = {}
    for m in re.finditer(r"""<a\b[^>]*href\s*=\s*["']([^"']+?\.xlsx?)(?:\?[^"']*)?["'][^>]*>(.*?)</a>""", t, re.S | re.I):
        txt = re.sub(r"<[^>]+>|&nbsp;", " ", m.group(2))
        d = re.search(r"(1\d\d)\s*[./年-]\s*(\d{1,2})", txt) or re.search(r"(1\d\d)\.(\d{1,2})\.\d{1,2}[^0-9]{0,40}$", re.sub(r"<[^>]+>", " ", t[max(0, m.start() - 200):m.start()]))
        if d and 1 <= int(d.group(2)) <= 12:
            u = html.unescape(m.group(1))
            u = "https:" + u if u.startswith("//") else "https://www.taiwanhouse.org.tw" + u if u.startswith("/") else u
            if u.startswith("https://www.taiwanhouse.org.tw/"):
                links.setdefault(f"{int(d.group(1)) + 1911}-{int(d.group(2)):02d}", u)
    if not links:
        k = t.find(".xls")
        say(f"  [house] 全聯會:頁面找不到檔案連結,片段:{t[max(0, k - 300):k + 100]!r}")
        return
    say(f"  [house] 全聯會:{len(links)} 個月({min(links)} ~ {max(links)})")
    p = os.path.join(D, "house_union.json")
    old = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}
    todo = sorted((k for k in links if k not in old or k == max(links)), reverse=True)
    if todo:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "xlrd", "openpyxl"], check=False)
    t0, ok, bad = time.time(), 0, []
    for k in todo:
        if time.time() - t0 > limit:
            say("  [house] 全聯會:時間到,剩下的下次再抓")
            break
        c = _get(links[k], 2)
        try:
            old[k] = _sheet_rows(c, links[k])
            ok += 1
        except Exception as e:
            bad.append(f"{k}:{e!r}"[:90])
        time.sleep(0.6)
    json.dump({k: old[k] for k in sorted(old)}, open(p, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    say(f"  [house] 全聯會:這次讀到 {ok} 個月,共 {len(old)} 個月" + (f";讀不了 {len(bad)} 個:{bad[:4]}" if bad else ""))
    if old:
        say(f"  [house] 全聯會最新 {max(old)} 前 6 列:{old[max(old)][:6]}")


def _bt_stat(a):
    """[報酬] → 筆數、平均、勝率、賺賠比(平均賺 ÷ 平均賠)、最差一成、虧損筆數"""
    a = sorted(a)
    n = len(a)
    if not n:
        return None
    w, l = [x for x in a if x > 0], [x for x in a if x < 0]
    k = (n - 1) * .1
    lo = int(k)
    p10 = a[lo] + (a[min(lo + 1, n - 1)] - a[lo]) * (k - lo)
    pr = None if not l else (sum(w) / len(w) if w else 0) / abs(sum(l) / len(l))
    return dict(n=n, avg=sum(a) / n * 100, win=len(w) / n * 100, pr=pr, p10=p10 * 100, nl=len(l))


def _rate_bt(RQ):
    """回測:某季房貸利率比一年前低 0.05 以上(亮燈)→ 下一季進場,看之後 4 / 8 季中古屋單價中位數漲跌。
    每季中古屋成交中位數 < 150 筆的縣市不納入。回傳 [(縣市, 季, 亮燈, {4:報酬, 8:報酬})]"""
    p = os.path.join(D, "house_dist_raw.json")
    if not os.path.exists(p):
        return []
    raw = json.load(open(p, encoding="utf-8"))
    out = []
    for c, dd in raw.items():
        t = {}
        for k, v in dd.get("_全", {}).items():
            if len(v) >= 5:
                t[(int(k.split("S")[0]) + 1911) * 4 + int(k[-1]) - 1] = v
        if not t or _median([v[4] for v in t.values()]) < 150:
            continue
        for i in sorted(t):
            q = f"{i // 4}Q{i % 4 + 1}"
            r = RQ.get(q)
            if not r or r[1] is None or not t.get(i + 1) or not t[i + 1][3]:
                continue
            f = {h: t[i + 1 + h][3] / t[i + 1][3] - 1 for h in (4, 8) if t.get(i + 1 + h) and t[i + 1 + h][3]}
            if f:
                out.append((c, q, r[1] <= RATE_LOW, f))
    return out


def _bt_html(bt):
    """回測卡片 HTML 與燈號用的摘要"""
    if not bt:
        return "", ""

    def pr(x):
        return "無虧損" if x["pr"] is None else f"{x['pr']:.2f}" if x["pr"] < 20 else "&gt;20"

    def tds(a, seg=True):
        x = _bt_stat(a)
        return "<td>0</td>" + "<td>—</td>" * 4 if not x else (
            f"<td data-v={x['n']}>{x['n']}</td>{_td(x['avg'])}<td data-v={x['win']:.2f}>{x['win']:.0f}%</td>"
            f"<td data-v={999 if x['pr'] is None else round(x['pr'], 3)}><b>{pr(x)}</b></td>{_td(x['p10'])}")

    def brief(a):
        x = _bt_stat(a)
        return "<td>—</td>" if not x else f"<td>{x['avg']:+.1f}%・{x['win']:.0f}%・{pr(x)}</td>"
    head = ["狀態", "筆數", "平均", "勝率", "賺賠比", "最差一成", "前段 ~2018<br>平均・勝率・賺賠比", "後段 2019~<br>平均・勝率・賺賠比"]
    grp = [("🔴 利率比一年前低", lambda r: r[2]), ("沒有比一年前低", lambda r: not r[2]), ("全部(對照)", lambda r: True)]
    big = ""
    for h, nm in ((4, "1 年"), (8, "2 年")):
        rows = "".join(f"<tr{' class=hl' if i == 0 else ''}><td>{g}</td>{tds([r[3][h] for r in bt if f(r) and h in r[3]])}"
                       + brief([r[3][h] for r in bt if f(r) and h in r[3] and int(r[1][:4]) <= 2018])
                       + brief([r[3][h] for r in bt if f(r) and h in r[3] and int(r[1][:4]) >= 2019]) + "</tr>" for i, (g, f) in enumerate(grp))
        big += f"<div class=bh>買進後持有 {nm} <small style='font-weight:400;color:#888'>往右滑看前後段</small></div><div class=w><table class=bt><tr>{''.join(f'<th>{x}</th>' for x in head)}</tr>{rows}</table></div>"
    # 亮燈期間(連續的季合成一段)
    qs = sorted({r[1] for r in bt if r[2]})
    ep = []
    for q in qs:
        i = int(q[:4]) * 4 + int(q[-1])
        if ep and i == ep[-1][2] + 1:
            ep[-1][1:] = [q, i]
        else:
            ep.append([q, q, i])
    er = ""
    for a, b, _ in ep:
        m = [r for r in bt if a <= r[1] <= b]
        er += f"<tr><td>{a}~{b}</td>{tds([r[3][4] for r in m if 4 in r[3]])}</tr>"
    cr = "".join(f"<tr><td>{c}</td>{tds(x)}{_td(y['avg'])}<td data-v={y['win']:.2f}>{y['win']:.0f}%</td></tr>" for c in CNTY
                 if (x := [r[3][4] for r in bt if r[0] == c and r[2] and 4 in r[3]]) and (y := _bt_stat([r[3][4] for r in bt if r[0] == c and 4 in r[3]])))
    nc = len({r[0] for r in bt})
    z = _bt_stat([r[3][4] for r in bt if r[2] and 4 in r[3]])
    zs = "" if not z else f"<small>持有 1 年:勝率 {z['win']:.0f}%・賺賠比 {pr(z)}・平均 {z['avg']:+.1f}%・{z['n']} 筆</small>"
    card = f"""<details class="cd rb" id=rbt><summary><b>🧪 回測:房貸利率比一年前低,之後房價怎麼走</b>{zs}</summary>
{big}
<div class=bh>亮燈其實只有 {len(ep)} 段期間(持有 1 年)</div><div class=w><table class=bt><tr>{''.join(f'<th>{x}</th>' for x in ['期間'] + head[1:6])}</tr>{er}</table></div>
<div class=nt><b>怎麼看:</b>先跟「全部(對照)」比,這段時間房價大多在漲,隨便哪季買勝率也很高。亮燈筆數多,是因為同一季 {nc} 個縣市各算一筆;真正獨立的只有上面 {len(ep)} 段,樣本少,當環境參考就好,不要單獨當買點。</div>
<details class=sub><summary>各縣市亮燈後 1 年(按表頭排序)</summary><div class=w><table class=st>{_th(['縣市', '筆數', '平均', '勝率', '賺賠比', '最差一成', '全部平均', '全部勝率'])}{cr}</table></div></details>
<details class=sub><summary>算法</summary><div class=nt>亮燈:該季五大銀行新承做房貸平均利率,比一年前同季低 {abs(RATE_LOW):.2f} 個百分點以上。亮燈後下一季進場(實價登錄約晚一個月公布),看持有 4 季、8 季後的中古屋單價中位數(屋齡 3 年以上)。
資料 {min(r[1] for r in bt)}~{max(r[1] for r in bt)},{nc} 縣市;成交太少的縣市不納入。賺賠比 = 平均賺 ÷ 平均賠;「&gt;20」是虧損只有一兩筆,數字會失真。未扣交易稅費、房貸利息,也沒算租金。每次更新會自動重算。</div></details>
<div class=nt>以上是歷史統計/回測,不是投資建議。</div></details>
"""
    x, y = _bt_stat([r[3][4] for r in bt if r[2] and 4 in r[3]]), _bt_stat([r[3][4] for r in bt if 4 in r[3]])
    t = lambda z: f"{z['n']} 筆,平均 {z['avg']:+.1f}%、勝率 {z['win']:.0f}%、賺賠比 {pr(z)}、最差一成 {z['p10']:+.1f}%"
    summ = "" if not x else f"<div class=als>過去亮燈後持有 1 年:{t(x)};對照組:{t(y)}。只有 {len(ep)} 段期間,樣本少。<a href=#rbt>看回測表 ↓</a></div>"
    return card, summ


BK_TAG = {}


def _union():
    """house_union.json → (月份索引由舊到新, {縣市: {月: [退會, 入會, 家數]}}, {月: 公布總計});月 = 年*12+月-1"""
    import re
    p = os.path.join(D, "house_union.json")
    if not os.path.exists(p):
        return [], {}, {}
    num = lambda v: float(v.replace(",", "")) if re.fullmatch(r"-?[\d,]+(\.\d+)?", v or "") else None
    U, tot = {}, {}
    for m, rows in json.load(open(p, encoding="utf-8")).items():
        k = int(m[:4]) * 12 + int(m[5:]) - 1
        for r in rows:
            if len(r) < 5:
                continue
            c = r[0].replace("台", "臺").replace(" ", "").replace("直轄市", "").replace("桃園縣", "桃園市").replace("臺南縣", "臺南市")
            v = [num(x) for x in r[2:5]]
            if v[2] is None:
                continue
            if c in ("總計", "合計"):
                tot[k] = int(v[2])
            elif c in CNTY:
                a = U.setdefault(c, {}).setdefault(k, [0, 0, 0])               # 早期臺南分兩個公會,相加
                U[c][k] = [x + int(y or 0) for x, y in zip(a, v)]
    ms = sorted(tot)
    return ms, U, tot


ST_DEEP, ST_BACK, ST_HOLD = 5.0, 2.0, 3      # 回穩:年減最深 ≥ 5%,縮小 2 個百分點以上,而且連續 3 個月維持
AREAS = {"北北基": ("臺北市", "新北市", "基隆市"), "桃竹苗": ("桃園市", "新竹市", "新竹縣", "苗栗縣"), "中彰投": ("臺中市", "彰化縣", "南投縣"),
         "雲嘉南": ("雲林縣", "嘉義市", "臺南市"), "高屏": ("高雄市", "屏東縣"), "宜花東": ("宜蘭縣", "花蓮縣", "臺東縣")}


def _stab(S):
    """{月: 家數} → 目前這波年減的狀態,以及歷來「確認回穩」的月份清單"""
    lo = low = None
    run, fired, ev, v = 0, False, [], None
    for k in sorted(S):
        if not S.get(k - 12):
            continue
        v = (S[k] / S[k - 12] - 1) * 100
        if v >= 0:
            lo, low, run, fired = None, None, 0, False
            continue
        if lo is None or v < lo:
            lo, low, run, fired = v, k, 0, False
            continue
        run = run + 1 if lo <= -ST_DEEP and v >= lo + ST_BACK else 0
        if run >= ST_HOLD and not fired:
            ev.append(k)
            fired = True
    return dict(now=v, lo=lo, low=low, run=run, ok=fired and run > 0, since=ev[-1] if fired and ev else None, ev=ev)


VOL_TH = 5.0                                    # 成交量燈號:近 6 個月年增減在 ±5% 內算持平(差距太小不算)


def _vol_series():
    """全國移轉棟數近 6 個月年增率 → [(YYYY-MM, %)]"""
    v = [(r["ym"], int(float(r["全國"]))) for r in _load("house_vol.csv")]
    d, S = dict(v), []
    py = lambda k: f"{int(k[:4]) - 1}{k[4:]}"
    for i in range(5, len(v)):
        w = [k for k, _ in v[i - 5:i + 1]]
        if all(py(k) in d for k in w):
            S.append((v[i][0], (sum(d[k] for k in w) / sum(d[py(k)] for k in w) - 1) * 100))
    return S


def _vol_st(S):
    """0 平常 / 1 量縮(≤ −5%)/ 2 止跌、觀察(量縮後回到 ±5%)/ 3 回升(量縮後一年內增加 ≥ 5%)"""
    x = S[-1][1]
    neg = max((i for i, (_, a) in enumerate(S) if a <= -VOL_TH), default=-99)
    pos = max((i for i, (_, a) in enumerate(S[:-1]) if a >= VOL_TH), default=-1)
    return 1 if x <= -VOL_TH else (2 if neg > pos else 0) if x < VOL_TH else (3 if len(S) - 1 - neg <= 12 else 0)


def _vol_marks():
    """每季底看一次狀態,剛變成 量縮/止跌/回升 才標 → {季: (月, 代碼)};最新一季用最新月份"""
    S, out, last = _vol_series(), {}, 0
    for i, (k, _) in enumerate(S):
        if int(k[5:]) % 3 == 0 or i == len(S) - 1:
            z = _vol_st(S[:i + 1])
            if z != last and z:
                out[int(k[:4]) * 4 + (int(k[5:]) - 1) // 3] = (k, "ros"[z - 1] if z < 3 else "g")
            last = z
    return out


def _vol_state():
    """全國成交量現況 → dict(st, v, lo, lom, ym, m 最新月棟數, my 當月年增)"""
    S = _vol_series()
    if not S:
        return None
    v = [(r["ym"], int(float(r["全國"]))) for r in _load("house_vol.csv")]
    neg = max((i for i, (_, a) in enumerate(S) if a <= -VOL_TH), default=-99)
    ep, i = [], len(S) - 1                                                      # 這一波最深:往回找到上一次量增 ≥5% 為止
    while i >= 0 and (S[i][1] < VOL_TH or i > neg):
        ep.append(S[i])
        i -= 1
    lom, lo = min(ep, key=lambda a: a[1]) if ep else S[-1]
    k = v[-1][0]
    return dict(st=_vol_st(S), v=S[-1][1], lo=lo, lom=lom, ym=k, m=v[-1][1], my=_pct(v[-1][1], dict(v).get(f"{int(k[:4]) - 1}{k[4:]}")))


def _pv_lamps():
    """最上方「房價」「成交量」止跌燈號"""
    qn = lambda q: f"{q // 4} Q{q % 4 + 1}"
    steps = lambda st, L: "<div class=stg>" + "".join(f"<span class='{'on s' + str(k) if st == k else ''}'>{t}</span>" for k, t in enumerate(L, 1)) + "</div>"

    def box(st, nm, hd, fact, sp, go, ac, lit, link):
        if lit:
            return (f"<div class='al {lit}' data-go={go}><div class=alh><span class=dot></span>{hd}</div>{sp}<div class=als>{fact}</div><ol>" + "".join(f"<li>{x}</li>" for x in ac)
                    + f"</ol><div class=als><a href=#{link}>看回測表 ↓</a></div></div>")
        return f"<div class='alo{' half' if st == 2 else ''}' data-go={go}><span class=dot></span>{nm}:{hd}。{fact}{sp}</div>"
    n = _nat_price()[3]
    p = {"r": 1, "o": 2, "g": 3}.get(n["st"], 0)
    pf = f"官方指數最新 {n['v']:+.1f}%({qn(n['q'])})" + (f",這波最深 {n['lo']:.1f}%({qn(n['lq'])})" if p else "")
    pf += f"{',縮小 2 個百分點以上才亮燈' if p in (1, 2) else ''}。" + ("" if n["dv"] is None else f"實價登錄中古屋 {qn(n['dq'])} 年增減 {n['dv']:+.1f}%。")
    a = box(p, "房價燈號", ["沒有明顯下跌,未亮", "還在跌,未亮", "跌勢停了但還沒止穩,觀察中", "房價止穩:跌幅明顯縮小"][p], pf, steps(p, ["① 在跌", "② 觀察", "③ 止穩"]), "bkc",
            ["<b>止穩代表不再變糟</b>,不是保證會漲;2008 年以來只有兩段明顯下跌,樣本很少", "<b>要自住的</b>:可以認真比價、出價,先看當地有沒有跟著止穩", "<b>對照成交量燈號</b>,量也回升時比較可靠"], "alg" if p == 3 else "", "pbt")
    d = _deal_run(_nat_price()[1])[2]
    if d["q"] is not None:
        w = {"r": 1, "o": 2, "g": 3}.get(d["st"], 0)
        f_ = f"實價登錄中古屋單價最新年增減 {d['v']:+.1f}%({qn(d['q'])})" + (f",這波最低 {d['lv']:+.1f}%({qn(d['lq'])})" if w else "") + (f"。兩季平均 {d['m']:+.1f}%,比最深縮小 {DL_BACK:.0f} 個百分點以上才亮燈" if w in (1, 2) else "") + "。"
        a += box(w, "實價登錄燈號", ["沒有明顯下跌,未亮", "還在跌,未亮", "跌勢停了,還沒確認落底,觀察中", f"實價登錄落底:低點在 {qn(d['lq']) if d['lq'] else ''}"][w], f_, steps(w, ["① 在跌", "② 觀察", "③ 落底確認"]), "bkc",
                 ["<b>意思是跌幅大致不會再擴大</b>,不是接下來會漲比較多:過去落底確認後 1 年,漲幅和平常差不多", "<b>要自住的</b>:可以開始認真看屋、比價、出價,不用急", "<b>官方指數還沒止穩前</b>先當早期訊號,實價登錄會受當季成交物件影響"], "alg" if w == 3 else "", "pbt")
    v = _vol_state()
    if not v:
        return a
    k, mt = v["st"], lambda t: t.replace("-", "/")
    vf = f"近 6 個月移轉棟數年增減 {v['v']:+.1f}%({mt(v['ym'])})" + (f",這波最深 {v['lo']:.1f}%({mt(v['lom'])})" if k else "") + (f",增加滿 {VOL_TH:.0f}% 才亮燈" if k in (1, 2) else "") + f"。單月 {v['m']:,} 棟" + ("" if v["my"] is None else f",年增減 {v['my']:+.1f}%") + "。"
    low = k == 3 and p in (1, 2)
    b = box(k, "成交量燈號", ["沒有明顯量縮,未亮", "量還在縮,未亮", "量縮停了,觀察中", "低點訊號:房價還沒漲,成交量先回升" if low else "成交量回升"][k], vf, steps(k, ["① 量縮", "② 止跌", "③ 回升"]), "vsc",
            ["<b>這是接近低點的訊號,不是最低點</b>:過去各縣市大約三次有一次,一年內還會再跌更深", "<b>要自住的</b>:可以積極看屋、多出幾次價,不用等到最低", "<b>看當地</b>:對照回穩總表的「◆ 低點訊號」名單"] if low else
            ["<b>市場回溫</b>,但房價已經沒在跌,不算便宜訊號", "<b>要自住的</b>:先比較實價登錄,不要追價"], ("alb" if low else "alg") if k == 3 else "", "pbt")
    return a + b


def _nat_note():
    n = _nat_price()[3]
    qn = lambda q: f"{q // 4} Q{q % 4 + 1}"
    d = "" if n["dv"] is None else f"實價登錄中古屋 {qn(n['dq'])} 年{'增' if n['dv'] >= 0 else '減'} {abs(n['dv']):.1f}%" + (",已經先轉正。" if n["dv"] >= 0 > n["v"] else "。")
    if n["st"] == "n":
        return f"<div class='pst n'><b>房價:沒有明顯下跌</b> 官方指數 {qn(n['q'])} 年增 {n['v']:+.1f}%。{d}</div>"
    t = {"r": "🔴 房價在跌", "o": "🟠 房價觀察中", "g": "🟢 房價止穩"}[n["st"]]
    e = f"官方指數年跌最深 {n['lo']:.1f}%({qn(n['lq'])}),最新 {n['v']:+.1f}%({qn(n['q'])})"
    e += "。" if n["st"] == "g" else f",縮小 {round(n['v'], 1) - round(n['lo'], 1):.1f} 個百分點,滿 2 個百分點才算止穩。"
    return f"<div class='pst {n['st']}'><b>{t}</b> {e}{d}</div>"


def _deal_note():
    d, qn = _deal_run(_nat_price()[1])[2], lambda q: f"{q // 4} Q{q % 4 + 1}"
    if d["q"] is None:
        return ""
    t = {"r": "🔴 實價登錄在跌", "o": "🟠 實價登錄觀察中", "g": "🟢 實價登錄落底確認", "n": "實價登錄:沒有明顯下跌"}[d["st"]]
    e = f"最新年增 {d['v']:+.1f}%({qn(d['q'])})。" if d["st"] == "n" else f"最低 {d['lv']:+.1f}%({qn(d['lq'])}),最新 {d['v']:+.1f}%({qn(d['q'])})" + (f",{qn(d['gq'])} 確認。" if d["st"] == "g" else f",兩季平均比最深縮小 {DL_BACK:.0f} 個百分點以上才算落底。")
    return f"<div class='pst {d['st']}'><b>{t}</b> {e}</div>"


def _vol_price():
    """成交量圖疊加的全國房價指數 [[年月, 指數, 年增%, 標示, 來源], ...]。2020Q1 起內政部住宅價格指數(每季);更早用信義房價指數(每年第 4 季),
    以 2020Q4 兩者相等換算接起來"""
    H = {r["q"]: _num(r["全國"]) for r in _load("house_hpi.csv")}
    if not H.get("2020Q4"):
        return []
    k = H["2020Q4"] / SINYI[2020]
    o = [[f"{y}-12", round(SINYI[y] * k, 1), round(_pct(SINYI[y], SINYI[y - 1]), 1), f"{y}Q4", 0] for y in sorted(SINYI) if y - 1 in SINYI and y < 2020]
    for q in sorted(H):
        if H[q]:
            y, n = int(q[:4]), int(q[-1])
            p = H.get(f"{y - 1}Q{n}")
            if y == 2020 and n == 4:
                p = SINYI[2019] * k
            o.append([f"{y}-{n * 3:02d}", H[q], round(_pct(H[q], p), 1) if p else None, q, 1])
    return o


def _nat_price():
    """全國房價年增:官方 = 信義指數(每年第 4 季,~2020)接內政部住宅價格指數(每季,2021~);成交 = 實價登錄中古屋單價,各縣市依筆數加權。
    標示:r 在跌(年跌 ≥2%)/ o 觀察(連兩季沒再破底)/ g 止穩(比最深縮小 ≥2 個百分點或轉正)。回傳 (官方, 成交, {季: 代碼}, 現況)"""
    off = {y * 4 + 3: _pct(SINYI[y], SINYI[y - 1]) for y in SINYI if y - 1 in SINYI and y <= 2020}
    H = {int(r["q"][:4]) * 4 + int(r["q"][-1]) - 1: _num(r["全國"]) for r in _load("house_hpi.csv")}
    off.update({q: _pct(v, H[q - 4]) for q, v in H.items() if q - 4 in H and q >= 2021 * 4})
    W, p = {}, os.path.join(D, "house_dist_raw.json")
    if os.path.exists(p):
        for dd in json.load(open(p, encoding="utf-8")).values():
            a = {(int(k.split("S")[0]) + 1911) * 4 + int(k[-1]) - 1: v for k, v in dd.get("_全", {}).items() if len(v) >= 5 and v[3] and v[4] >= 30}
            for q in a:
                if q - 4 in a:
                    W.setdefault(q, []).append((_pct(a[q][3], a[q - 4][3]), min(a[q][4], a[q - 4][4])))
    deal = {q: sum(x * n for x, n in v) / sum(n for _, n in v) for q, v in W.items() if len(v) >= 10}
    mk, lo, lq, st, hold = {}, 0, None, "n", 0
    for q in sorted(off):
        v = off[q]
        if st in "ro":
            if v < lo:
                lo, lq, hold = v, q, 0
                if st == "o":
                    st = mk[q] = "r"
            elif v >= lo + 2 or v >= 0:
                st = mk[q] = "g"
            else:
                hold += 1
                if hold >= 2 and st == "r":
                    st = mk[q] = "o"
        elif v <= -2 and (st == "n" or v < lo):
            st = mk[q] = "r"
            lo, lq, hold = v, q, 0
        elif st == "g" and v >= 0:
            st, lo = "n", 0
    return off, deal, mk, dict(st=st, lo=lo, lq=lq, q=max(off), v=off[max(off)], dq=max(deal) if deal else None, dv=deal[max(deal)] if deal else None)


DL_DEEP, DL_BACK = 1.0, 2.0                              # 實價登錄落底:兩季平均年跌 ≥ 1%,之後比最深縮小 2 個百分點以上


def _deal_run(y):
    """實價登錄中古屋單季年增 {季: %} → ({季: r/o/g}, [落底季], 現況)。用兩季平均判斷(單季跳動大);落底季 = 確認後回頭看,這一波單季最低的那一季"""
    m = {q: (y[q] + y[q - 1]) / 2 for q in y if q - 1 in y}
    mk, lows, st, lo, hold, q0, gq = {}, [], "n", 0, 0, None, None
    for q in sorted(m):
        v = m[q]
        if st in "ro":
            if v < lo:
                lo, hold = v, 0
                if st == "o":
                    st = mk[q] = "r"
            elif v >= lo + DL_BACK:
                st, gq = "g", q
                mk[q] = "g"
                lows.append(min((k for k in range(q0 - 1, q + 1) if k in y), key=lambda k: y[k]))
            else:
                hold += 1
                if hold >= 2 and st == "r":
                    st = mk[q] = "o"
        elif v <= -DL_DEEP and (st == "n" or v < lo):
            st = mk[q] = "r"
            lo, hold, q0 = v, 0, q
        elif st == "g" and (v >= 0 and q - gq >= 4):
            st = "n"
    a = max(m) if m else None
    lq = lows[-1] if st == "g" else min((k for k in range(q0 - 1, a + 1) if k in y), key=lambda k: y[k]) if st in "ro" else None
    return mk, lows, dict(st=st, q=a, v=y.get(a), m=m.get(a), lo=lo, lq=lq, lv=y.get(lq), gq=gq)


def _deal_bt():
    """各縣市實價登錄中古屋單價:落底確認後持有 1 年(4 季)→ [(縣市, 季, 報酬, 一年內又更低)], 對照同格式"""
    p, sg, al = os.path.join(D, "house_dist_raw.json"), [], []
    raw = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}
    for c, dd in raw.items():
        a = {(int(k.split("S")[0]) + 1911) * 4 + int(k[-1]) - 1: v[3] for k, v in dd.get("_全", {}).items() if len(v) >= 5 and v[3] and v[4] >= 30}
        y = {q: _pct(a[q], a[q - 4]) for q in a if q - 4 in a}
        al += [(c, q, a[q + 5] / a[q + 1] - 1, 0) for q in y if q + 5 in a and q + 1 in a]
        mk, lows, _ = _deal_run(y)
        for q, l in zip(sorted(k for k in mk if mk[k] == "g"), lows):
            if q + 5 in a and q + 1 in a:
                sg.append((c, q, a[q + 5] / a[q + 1] - 1, int(any(y.get(k, 9e9) < y[l] for k in range(q + 1, q + 5)))))
    return sg, al


def _deal_bt_html():
    sg, al = _deal_bt()
    if not sg:
        return ""
    pr = lambda x: "無虧損" if x["pr"] is None else f"{x['pr']:.2f}"

    def row(n, a, cls=""):
        x, sp = _bt_stat([r[2] for r in a]), []
        for f in (lambda q: q < 2020 * 4, lambda q: q >= 2020 * 4):
            z = _bt_stat([r[2] for r in a if f(r[1])])
            sp.append("<td>—</td>" if not z else f"<td>{z['avg']:+.1f}%・{z['win']:.0f}%・{pr(z)}({z['n']} 筆)</td>")
        return f"<tr{cls}><td>{n}</td><td>{x['n']}</td>{_td(x['avg'])}<td>{x['win']:.0f}%</td><td><b>{pr(x)}</b></td>{_td(x['p10'])}{''.join(sp)}</tr>"
    rb = sum(r[3] for r in sg)
    return ("<div class=bh>實價登錄落底確認後,下一季買進,持有 1 年</div><div class=w><table class=bt><tr>" + "".join(f"<th>{x}</th>" for x in ["當時的實價登錄", "筆數", "平均", "勝率", "賺賠比", "最差一成", "前段 ~2019", "後段 2020~"]) + "</tr>"
            + row("全部(對照)", al) + row("🟢 落底確認", sg, " class=hg") + "</table></div>"
            f"<div class=nt><b>落底確認的用處是「跌幅大致不會再擴大」,不是漲比較多</b>:{len(sg)} 次裡有 {rb} 次一年內年增率又跌得更深,漲幅則和平常差不多。各縣市中古屋單價中位數,沒扣稅費和持有成本;筆數少,只當參考。</div>")


def _broker_html():
    """房仲家數 × 房價:每季走勢、退會、燈號、縣市狀態、回測"""
    ms, U, tot = _union()
    if len(ms) < 30:
        return "", "", [], None
    base = [c for c in U if c not in UNION_NEW]
    N = {k: sum(U[c].get(k, [0, 0, 0])[2] for c in base) for k in ms}
    OUT = {k: sum(U[c].get(k, [0, 0, 0])[0] for c in base) for k in ms}
    last = ms[-1]
    lab = f"{last // 12}/{last % 12 + 1}"
    qend = lambda q: q * 3 + 2                                                  # 季(年*4+季-1)→ 季底月份
    lq = (last + 1) // 3 - 1                                                    # 最後一個完整的季
    uq = lambda S: {q: S[qend(q)] for q in range(ms[0] // 3, lq + 1) if qend(q) in S}
    gr = lambda S, d: {q: _pct(S[q], S[q - d]) for q in S if S.get(q - d)}
    first = lambda S, q: S.get(q) is not None and S[q] >= 0 and all(S.get(q - k) is not None and S[q - k] < 0 for k in (1, 2))   # 連 2 季負之後第一次不負
    NQ = uq(N)
    g1, g4 = gr(NQ, 1), gr(NQ, 4)
    yoy = _pct(N[last], N[last - 12])
    o12 = sum(OUT[k] for k in range(last - 11, last + 1))
    er = o12 / N[last - 12] * 100
    # --- 燈號
    tq = next((q for q in range(lq, lq - 4, -1) if first(g1, q)), None)          # 近 4 季內止跌,而且之後沒有再跌破
    ns = _stab(N)
    stop = ns["ok"] or (tq is not None and N[last] >= NQ[tq - 1])
    wasneg = any(_pct(N[k], N[k - 12]) < 0 for k in range(last - 12, last) if k - 12 in N)
    stg = 3 if yoy >= TURN and wasneg else 2 if yoy < TURN and stop else 1 if yoy < 0 else 0
    steps = "<div class=stg>" + "".join(f"<span class='{'on s' + str(k) if stg == k else ''}'>{t}</span>" for k, t in ((1, "① 還在減少"), (2, "② 回穩"), (3, "③ 由減轉增"))) + "</div>"
    nneg = 0
    while g1.get(lq - nneg) is not None and g1[lq - nneg] < 0:
        nneg += 1
    up3 = 0                                                                      # 月增連續幾個月不減
    while last - up3 - 1 in N and N[last - up3] >= N[last - up3 - 1]:
        up3 += 1
    w = lambda v, a="增", b="減": f"{b if v < 0 else a} {abs(v):.1f}%"
    fact = (f"公會會員 {tot[last]:,} 家({lab}),年{w(yoy)};{lq // 4} Q{lq % 4 + 1} 季{w(g1[lq])}" + (f",已連減 {nneg} 季" if nneg > 1 else "") + f"。近一年退會 {o12:,} 家")
    fact += f"。月增連續 {up3} 個月不減(連 3 個月以上比較可信)" if up3 else f"。{last % 12 + 1} 月還在月減"
    if stg >= 2:
        hd, ac = (("房仲家數回穩:可以開始看屋、慢慢議價", ["<b>不用急</b>:過去回穩後 1 年,房價漲得比平常少,有時間慢慢挑", "<b>要自住的</b>:可以認真比較、多出幾次價,重點放在議價", "<b>先確認當地</b>:該縣市的量和價有沒有跟著止穩"])
                  if stg == 2 else ("房仲家數由減轉增:房市回溫", ["<b>這是確認,不是便宜訊號</b>:過去轉增後 1 年,房價漲幅和平常差不多", "<b>適合打算抱 3 年以上的人</b>,先比較實價登錄,不要追價", "<b>對照利率燈號</b>和該縣市的量、價,不要單獨當買點"]))
        lamp = (f"<div class='al{' alg' if stg == 2 else ''}' data-go=bkc><div class=alh><span class=dot></span>{hd}</div>{steps}<div class=als>{fact}。</div><ol>" + "".join(f"<li>{x}</li>" for x in ac)
                + "</ol><div class=als><a href=#bkt>看回測表 ↓</a></div></div>")
    else:
        lamp = f"<div class=alo data-go=bkc><span class=dot></span>房仲家數燈號:{'還在減少,未亮' if stg == 1 else '未亮'}。{fact}{steps}</div>"
    # --- 回穩清單:縣市 + 區域
    mt = lambda k: f"{k // 12}/{k % 12 + 1}"
    SS = {c: {k: v[2] for k, v in U[c].items()} for c in base}
    for a, cs in AREAS.items():
        SS[a] = {k: sum(U[c][k][2] for c in cs) for k in ms if all(k in U[c] for c in cs)}
    TS = {c: _stab(x) for c, x in SS.items() if x.get(last, 0) >= 30}
    good = [c for c in TS if TS[c]["ok"]]
    watch = [c for c in TS if not TS[c]["ok"] and TS[c]["run"] > 0]
    worse = [c for c in TS if TS[c]["now"] <= -ST_DEEP and c not in good + watch]
    slow = [c for c in TS if -ST_DEEP < TS[c]["now"] < 0 and c not in good + watch]
    plus = [c for c in TS if TS[c]["now"] >= 0]
    key = lambda c: TS[c]["now"]
    stl = f"<div class=nt>📍 各地回穩狀況看上面的<a href=#stc>「各縣市回穩總表」</a>。目前房仲已回穩:{'、'.join(c for c in good if c not in AREAS) or '沒有'};觀察中:{'、'.join(c for c in watch if c not in AREAS) or '沒有'}。</div>"
    # --- 縣市表
    rows, tc = "", []
    for c in [c for c in CNTY if c in U]:
        u = U[c]
        if last not in u:
            continue
        q = uq({k: v[2] for k, v in u.items()})
        cg = gr(q, 1)
        y = _pct(u[last][2], u[last - 12][2]) if last - 12 in u else None
        o = sum(u[k][0] for k in range(last - 11, last + 1) if k in u) if last - 12 in u else None
        if c in good:
            tc.append(c)
        st = "<b class=rgrn>回穩</b>" if c in good else "<b class=rorg>觀察中</b>" if c in watch else "—" if y is None else "減少中" if y < 0 else "增加中" if y > 0 else "持平"
        rows += (f"<tr><td>{c}</td><td>{st}</td><td data-v={u[last][2]}>{u[last][2]:,}</td>{_td(cg.get(lq))}{_td(y)}<td data-v='{'' if o is None else o}'>{'—' if o is None else o}</td>"
                 f"<td data-v='{'' if o is None else round(o / u[last - 12][2] * 100, 2)}'>{'—' if o is None else f'{o / u[last - 12][2] * 100:.1f}%'}</td></tr>")
    ct = _th(["縣市", "狀態", "家數", f"{lq // 4}Q{lq % 4 + 1}季增", "年增", "近一年退會", "退會率"]) + rows
    # --- 回測:各縣市每季,訊號出現後下一季買,屋齡 3 年以上中古屋單價
    bt = []
    p = os.path.join(D, "house_dist_raw.json")
    raw = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}
    for c in base:
        t = {(int(k.split("S")[0]) + 1911) * 4 + int(k[-1]) - 1: v for k, v in raw.get(c, {}).get("_全", {}).items() if len(v) >= 5 and v[3]}
        if not t or _median([v[4] for v in t.values()]) < 150:
            continue
        q = uq({k: v[2] for k, v in U[c].items()})
        a, b = gr(q, 1), gr(q, 4)
        for k in sorted(b):
            if q[k - 4] < 30 or k + 1 not in t:
                continue
            f = {h: t[k + 1 + h][3] / t[k + 1][3] - 1 for h in (4, 12) if k + 1 + h in t}
            if f:
                e4 = sum(U[c][m][0] for m in range(qend(k) - 11, qend(k) + 1) if m in U[c]) / q[k - 4] * 100
                bt.append((k, a[k], b[k], first(a, k), first(b, k), e4, f, 0))
        for m in _stab(SS[c])["ev"]:                                            # 回穩(每月判斷)→ 下一季進場
            k = m // 3
            if U[c][m][2] >= 30 and k + 1 in t:
                f = {h: t[k + 1 + h][3] / t[k + 1][3] - 1 for h in (4, 12) if k + 1 + h in t}
                if f:
                    bt.append((k, 0, 0, False, False, 7, f, 1))
    pr = lambda x: "無虧損" if x["pr"] is None else f"{x['pr']:.2f}" if x["pr"] < 20 else "&gt;20"

    def cells(a):
        x = _bt_stat(a)
        return "<td>0</td>" + "<td>—</td>" * 4 if not x else f"<td>{x['n']}</td>{_td(x['avg'])}<td>{x['win']:.0f}%</td><td><b>{pr(x)}</b></td>{_td(x['p10'])}"

    def brief(a):
        x = _bt_stat(a)
        return "<td>—</td>" if not x else f"<td>{x['avg']:+.1f}%・{x['win']:.0f}%・{pr(x)}({x['n']} 筆)</td>"
    grp = [("全部(對照)", lambda r: not r[7]), ("年減 ≥ 5%", lambda r: r[2] <= -5), ("🟢 回穩", lambda r: r[7]), ("季增轉正", lambda r: r[3]), ("🔴 年增轉正", lambda r: r[4]),
           ("退會率 ≥ 10%", lambda r: r[5] >= 10), ("退會率 &lt; 6%", lambda r: r[5] < 6)]
    big = ""
    for h, nm in ((4, "1 年"), (12, "3 年")):
        big += (f"<div class=bh>下一季買進,持有 {nm} <small style='font-weight:400;color:#888'>往右滑看前後段</small></div><div class=w><table class=bt><tr>"
                + "".join(f"<th>{x}</th>" for x in ["當時的房仲", "筆數", "平均", "勝率", "賺賠比", "最差一成", "前段 ~2019", "後段 2020~"]) + "</tr>"
                + "".join(f"<tr{' class=hl' if g.startswith('🔴') else ' class=hg' if g.startswith('🟢') else ''}><td>{g}</td>{cells([r[6][h] for r in bt if f(r) and h in r[6]])}"
                          + brief([r[6][h] for r in bt if f(r) and h in r[6] and r[0] < 2020 * 4]) + brief([r[6][h] for r in bt if f(r) and h in r[6] and r[0] >= 2020 * 4])
                          + "</tr>" for g, f in grp) + "</table></div>")
    zl = lambda n, f: "" if not (z := _bt_stat([r[6][4] for r in bt if f(r) and 4 in r[6]])) else f"<small>{n},持有 1 年:勝率 {z['win']:.0f}%・賺賠比 {pr(z)}・平均 {z['avg']:+.1f}%・{z['n']} 筆</small>"
    zs = zl("回穩", grp[2][1]) + zl("年增轉正", grp[4][1]) + zl("全部(對照)", grp[0][1])
    card = f"""<div class=cd id=bkc><h3>🏢 房仲家數 × 房價</h3>{_nat_note()}{_deal_note()}<div class=rd id=kr></div><svg id=ks viewBox="0 0 760 620"></svg>
<div class=lg><span><i style="background:#5a32a3;height:3px;vertical-align:4px"></i>家數年增率</span><span><i style="background:#e67e22;height:3px;vertical-align:4px"></i>房價年漲跌(官方指數)</span><span><i style="height:0;border-top:2.5px dashed #0899b8;vertical-align:4px"></i>實價登錄中古屋</span><span><i style="background:#d9534f"></i><i style="background:#2e9e5b;margin-left:-3px"></i>家數季增/季減</span><span><i style="background:#8a94a6"></i>每季退會家數</span><span><i style="background:#e8e8ee"></i>年減期間</span><span style="color:#1e8449;font-weight:700">● 回穩</span><span style="color:#e60000;font-weight:700">● 年增轉正(確認)</span><span style="color:#ef7d00;font-weight:700">○ 季增轉正</span><span><b>▲▼ 是成交量:</b><b style="color:#d32f2f">▼ 量縮</b>　<b style="color:#ef7d00">◆ 止跌(觀察)</b>　<b style="color:#1e8449">▲ 回升</b></span><span><b>方塊是房價:</b><b style="color:#d32f2f">■ 在跌</b>　<b style="color:#ef7d00">■ 觀察</b>　<b style="color:#1e8449">■ 止穩</b></span><span><b>空心方塊、★ 是實價登錄(虛線):</b><b style="color:#d32f2f">□ 在跌</b>　<b style="color:#ef7d00">□ 觀察</b>　<b style="color:#b8560a">★ 落底</b>　<b style="color:#1e8449">□ 確認</b></span></div>
<div class=nt><b>方塊看房價:</b>官方指數年跌超過 2% 標「在跌」,連兩季沒再破底標「觀察」,比最深縮小 2 個百分點以上或轉正才標「止穩」。官方指數 2020 年以前是信義指數(一年一點),之後是內政部指數(每季);虛線的實價登錄比較早反應,但受成交物件影響,只當參考。<b>★ 落底</b>是那一波單季最低點,要等「□ 確認」(兩季平均比最深縮小 2 個百分點以上)後才回頭標上去,當下看不出來。2008 年以來只有兩段明顯下跌,<b>樣本太少,不能當買賣訊號</b>。<br><b>成交量</b>用全國移轉棟數近 6 個月和一年前比:少 5% 以上是「量縮」,量縮後回到 ±5% 以內是「止跌(觀察)」,再增加到 5% 以上才是「回升」。量通常比房價早動,但假訊號不少。<br><b>圓點看房仲,先綠後紅:</b>回穩(綠)是年減最深超過 5%、再縮小 2 個百分點以上;年增轉正(紅)比較慢,當確認。橘圈是季增第一次轉正。它們反映市場冷熱,<b>不是特別好的買點</b>(看下面回測)。季增有季節性,第 4 季退會通常最多。<br>
2020 Q3 以前是內政部經紀業備查家數,之後改用房仲全聯會會員家數;兩者重疊的 5 年,年增率走勢幾乎一樣(相關 0.99)。增減已排除中途才加入的嘉義縣、澎湖縣、金門縣。</div>
{stl}
<details class=sub><summary>各縣市最新家數、退會率({lab}){('・回穩:' + '、'.join(tc)) if tc else ''}</summary><div class=w><table class=st>{ct}</table></div><div class=nt>退會率 = 近一年退會家數 ÷ 一年前家數。退會不一定都是倒閉,也可能是合併或轉移,但這是最接近「收店」的數字。</div></details>
<div class=nt>來源:房仲全聯會「各公會會員家數消長統計表」(每月,自動更新)、內政統計月報、信義房價指數(政大整理,每年第四季)、內政部住宅價格指數、實價登錄。</div></div>
<details class="cd rb" id=bkt><summary><b>🧪 回測:房仲家數變化之後,房價怎麼走</b>{zs}</summary>{big}
<div class=nt><b>怎麼看:</b>先跟「全部(對照)」比。回穩後很少賠,但 1 年漲得比平常少;季增轉正比平常差,年增轉正和平常差不多;退會越多的時候,之後房價漲得越慢。所以房仲家數適合看市場冷熱,不適合單獨當買點。<br>
<b>算法:</b>回穩 = 年減最深 ≥ {ST_DEEP:.0f}%、縮小 {ST_BACK:.0f} 個百分點以上、連續 {ST_HOLD} 個月(過去約 2 成在 1 年內又惡化)。{len({c for c in base})} 縣市每季的公會會員家數,訊號出現後下一季進場,看屋齡 3 年以上中古屋單價中位數。轉正 = 連續 2 季以上是負的,之後第一次不是負的。家數不到 30 家、成交太少的縣市不納入。同一季很多縣市一起漲跌,實際獨立的樣本比筆數少。未扣交易稅費。<br>以上是歷史統計/回測,不是投資建議。</div></details>
"""
    # --- 圖:2020Q3 以前內政部,之後全聯會
    B = {2007 * 4 + k: v for k, v in enumerate(BROKER_Q)}
    G, Z = gr(B, 1), gr(B, 4)
    mb = max(B)
    G.update({q: v for q, v in g1.items() if q > mb})
    Z.update({q: v for q, v in g4.items() if q > mb})
    OQ = {}
    for k in ms:
        if k // 3 > ms[0] // 3:
            OQ[k // 3] = OQ.get(k // 3, 0) + OUT[k]
    gs, lo = set(), 0                                                           # 圖上的回穩點(每季)
    for q in sorted(Z):
        lo = 0 if Z[q] >= 0 else min(lo, Z[q])
        if lo <= -ST_DEEP and lo + ST_BACK <= Z[q] < 0:
            gs.add(q)
            lo = 0
    data = []
    NP, ND, NM, _ns = _nat_price()
    VQ, VM = {}, _vol_marks()
    DM, DLW, _ = _deal_run(ND)
    for a, x in _vol_series():
        VQ[int(a[:4]) * 4 + (int(a[5:]) - 1) // 3] = x
    rr = lambda v: None if v is None else round(v, 2)
    for q in range(2008 * 4, last // 3 + 1):
        y, k = q // 4, q % 4
        part = q > lq                                                           # 還沒結束的季:年增用最新月份,季增先不算
        z = yoy if part else Z.get(q)
        data.append([lab if part else f"{y} Q{k + 1}", rr(z), None if part else rr(G.get(q)), rr(NP.get(q)),
                     B[q] if q <= mb else tot[last] if part else tot[qend(q)], OQ.get(q), 0 if part else int(first(G, q)), 0 if part else int(first(Z, q)), int((z or 0) < 0), int(part), int(q in gs), rr(ND.get(q)), NM.get(q), rr(VQ.get(q)), VM.get(q, (0, None))[1], DM.get(q), int(q in DLW)])
    global BK_TAG
    BK_TAG = {c: ('g', '房仲回穩') for c in good} | {c: ('o', '房仲觀察中') for c in watch}
    info = dict(ts=TS, good=good, watch=watch, worse=worse, lab=lab, last=last, ss=SS, mt=mt, key=key)
    return card, lamp, data, info


PR_DEEP, PR_BACK, PR_CAP = 2.0, 2.0, -5.0      # 價格回穩:年跌最深 ≥ 2%,縮小 2 個百分點以上或轉正,而且現在年跌小於 5%


DT_DEEP, DT_MIN = 5.0, 20                       # 鄉鎮市區:兩季平均、年跌最深 ≥ 5% 才算,近 8 季每季成交中位數 ≥ 20 筆才判斷


def _pstab(Y, deep=PR_DEEP):
    """{季: 年增%} → 目前狀態與歷來回穩的季"""
    ev, lo, low, fired, v = [], 0, None, False, None
    ep = None                                                                   # 最近一波 (最深, 哪一季, 回穩季)
    for q in sorted(Y):
        v = Y[q]
        if v >= 0:
            if lo <= -deep and not fired:
                ev.append(q)
                ep = (lo, low, q)
            lo, low, fired = 0, None, False
            continue
        if v < lo:
            lo, low, fired = v, q, False
            if lo <= -deep:
                ep = (lo, low, None)
            continue
        if not fired and lo <= -deep and v >= lo + PR_BACK and v > PR_CAP:
            ev.append(q)
            ep = (lo, low, q)
            fired = True
    return dict(now=v, ep=ep, ev=ev, open=(v is not None and v < 0), fired=fired)


def _pst(x, lq, deep=PR_DEEP):
    """(代碼, 標籤, 說明) 代碼 g 回穩 / o 縮小中 / r 還在跌 / n 其他"""
    v, ep = x["now"], x["ep"]
    rec = ep and ep[2] is not None and lq - ep[2] < 6                             # 一年半內回穩的才算這一波
    d = f"{ep[0]:.1f}% → {v:+.1f}%" if ep and (rec or v < 0 and ep[2] is None) else f"{v:+.1f}%"
    if v >= 0:
        return ("g", "已轉正", d) if rec else ("n", "上漲", d)
    if x["fired"]:
        return ("g", "回穩", d) if v > PR_CAP else ("o", "又轉弱", d)            # 回穩後又跌回 5% 以上
    if ep and ep[2] is None and ep[0] <= -deep:
        return ("o", "跌幅縮小", d) if v >= ep[0] + PR_BACK else ("r", "還在跌", f"{v:+.1f}%" + (" 這波最低" if v <= ep[0] else f"(最深 {ep[0]:.1f}%)"))
    return "n", "小跌", f"{v:+.1f}%"


def _marks(y, deep=PR_DEEP):
    """走勢圖標示:狀態剛變成 r 在跌 / o 待觀察 / g 回穩 的季 → [(季, 代碼)]"""
    out, last, qs = [], "n", sorted(y)
    ev = set(_pstab(y, deep)["ev"])
    for k, q in enumerate(qs):
        z = _pst(_pstab({a: y[a] for a in qs[:k + 1]}, deep), q, deep)[0]
        if q in ev or z != last and z in "or":
            out.append((q, "g" if q in ev else z))
        last = z
    return out


def _dist_price(raw, lq):
    """各鄉鎮市區:兩季平均單價年增與狀態 → {縣市: {區: dict(y, s, st, vol)}}"""
    qi = lambda k: (int(k.split("S")[0]) + 1911) * 4 + int(k[-1]) - 1
    out = {}
    for c in CNTY:
        for t, sv in raw.get(c, {}).items():
            if t == "_全":
                continue
            v = {qi(k): (x[3], x[4]) for k, x in sv.items() if len(x) >= 5 and x[3] and x[4]}
            vol = _median([v.get(q, (0, 0))[1] for q in range(lq - 7, lq + 1)])
            if vol < DT_MIN:
                continue
            S = {q: (v[q][0] * v[q][1] + v[q - 1][0] * v[q - 1][1]) / (v[q][1] + v[q - 1][1]) for q in sorted(v) if q - 1 in v}
            y = {q: _pct(S[q], S[q - 4]) for q in S if q - 4 in S}
            if lq not in y:
                continue
            x = _pstab(y, DT_DEEP)
            out.setdefault(c, {})[t] = dict(p={q: a[0] for q, a in v.items()}, y=y, s=x, st=_pst(x, lq, DT_DEEP), vol=vol)
    return out


def _low_sig(PX):
    """低點訊號:中古屋單價近兩季平均年跌 + 移轉棟數近兩季年增。回傳 ({縣市:{季:量年增}}, {縣市:[訊號第一次出現的季]}, {縣市:[年跌且量還在減的季]})"""
    cv, VY, LO, DN = _load("house_vol_cnty.csv"), {}, {}, {}
    for c, px in PX.items():
        m = {}
        for r in cv:
            v = _num(r.get(c))
            if v is not None:
                m.setdefault(int(r["ym"][:4]) * 4 + (int(r["ym"][5:]) - 1) // 3, []).append(v)
        V = {q: sum(a) for q, a in m.items() if len(a) == 3}
        two = lambda S: {q: S[q] + S[q - 1] for q in S if q - 1 in S}
        yy = lambda S: {q: _pct(S[q], S[q - 4]) for q in S if S.get(q - 4)}
        vy, py = yy(two(V)), yy(two(px))
        VY[c] = vy
        on = {q for q in py if py[q] < 0 and vy.get(q, -1) > 0}
        LO[c] = sorted(q for q in on if q - 1 not in on)
        DN[c] = sorted(q for q in py if py[q] < 0 and vy.get(q, 1) < 0)
    return VY, LO, DN


def _stable_html(info):
    """各縣市回穩總表:價格 × 房仲 + 走勢小圖 + 價格回測。回傳 (html, js 資料, {縣市: 價格回穩的季})"""
    p = os.path.join(D, "house_dist_raw.json")
    if not info or not os.path.exists(p):
        return "", {}, {}
    raw = json.load(open(p, encoding="utf-8"))
    qn = lambda q: f"{q // 4} Q{q % 4 + 1}"
    PX, PY = {}, {}
    for c in CNTY:
        t = {(int(k.split("S")[0]) + 1911) * 4 + int(k[-1]) - 1: v for k, v in raw.get(c, {}).get("_全", {}).items() if len(v) >= 5 and v[3]}
        if t and _median([v[4] for v in t.values()]) >= 150:
            PX[c] = {q: v[3] for q, v in t.items()}
            PY[c] = {q: _pct(PX[c][q], PX[c][q - 4]) for q in sorted(PX[c]) if q - 4 in PX[c]}
    if not PX:
        return "", {}, {}
    lq = max(max(v) for v in PX.values())
    PS = {c: _pstab(y) for c, y in PY.items()}
    ts, mt = info["ts"], info["mt"]

    def pst(c):
        return _pst(PS[c], lq) if c in PS else ("x", "成交太少", "")
    DT = _dist_price(raw, lq)

    def bst(c):
        if c not in ts:
            return "x", "家數太少", ""
        x = ts[c]
        d = f"{x['lo']:.1f}% → {x['now']:+.1f}%" if x["now"] < 0 and x["lo"] <= -ST_DEEP else f"{x['now']:+.1f}%"
        if c in info["good"]:
            return "g", "回穩", d
        if c in info["watch"]:
            return "o", f"觀察中 {x['run']}/{ST_HOLD}", d
        if x["now"] >= 0:
            return "n", "沒有減少", d
        return ("r", "還在減", f"{x['now']:+.1f}%" + (" 這波最低" if x["now"] <= x["lo"] + .05 else f"(最深 {x['lo']:.1f}%)")) if x["now"] <= -ST_DEEP else ("n", "小幅減少", d)
    M = {c: (pst(c), bst(c)) for c in CNTY if c in PS or c in ts}
    both = [c for c in M if M[c][0][0] == "g" and M[c][1][0] == "g"]
    VY, LO, DN = _low_sig(PX)
    lows = sorted((c for c in LO if LO[c] and lq - LO[c][-1] < 4), key=lambda c: -LO[c][-1])
    near = [c for c in M if M[c][0][0] == "g" and M[c][1][0] == "o"]
    ponly = [c for c in M if M[c][0][0] == "g" and M[c][1][0] not in "go"]
    bonly = [c for c in M if M[c][1][0] == "g" and M[c][0][0] != "g"]
    bad = [c for c in M if M[c][0][0] in "ro" and c not in both + near + ponly + bonly]
    rest = [c for c in M if c not in both + near + ponly + bonly + bad]
    order = both + near + ponly + bonly + bad + rest
    sc = {"g": 3, "o": 2, "n": 1, "r": 0, "x": -1}
    cell = lambda x: f"<td data-v={sc[x[0]]}><span class='sc {x[0] if x[0] != 'x' else 'n'}'>{x[1]}</span>" + (f"<br><small>{x[2]}</small>" if x[2] else "") + "</td>"
    def dn(c):
        k = [x["st"][0] for x in DT.get(c, {}).values()]
        a = [f"<span style='color:{w}'>{n} {k.count(z)}</span>" for z, n, w in (("g", "回穩", "#1e8449"), ("o", "待觀察", "#c05e00"), ("r", "在跌", "#a61b1b")) if k.count(z)]
        if VY.get(c):
            v = VY[c][max(VY[c])]
            a.insert(0, f"<span style='color:#555'>成交量 {v:+.0f}%</span>")
        if c in lows:
            a.insert(0, "<span style='color:#1565c0'>◆ 低點訊號</span>")
        return "<br><small>" + "<br>".join(a) + "</small>" if a else ""
    rows = "".join(f"<tr data-c={c}{' class=star' if c in both else ''}><td>{'⭐ ' if c in both else ''}{c}{dn(c)}</td>{cell(M[c][0])}{cell(M[c][1])}</tr>" for c in order)
    nm = lambda cs: "".join(f"<button type=button class=cb data-c={c}>{c}</button>" for c in cs) or "<span class=no>目前沒有</span>"
    ar = "".join(f"<span class='sc {b[0]}'>{a}<i>{b[1]} {ts[a]['now']:+.1f}%</i></span>" for a in AREAS if a in ts for b in [bst(a)])
    # --- 價格回測
    bt = []
    BE = {c: sorted(m // 3 for m in ts[c]["ev"]) for c in ts if c in PX}
    for c, y in PY.items():
        qs = sorted(y)
        fw = lambda q: {h: PX[c][q + 1 + h] / PX[c][q + 1] - 1 for h in (4, 12) if q + 1 in PX[c] and q + 1 + h in PX[c]}
        for q in qs:
            bt.append(("all", q, fw(q)))
            if y[q] < 0:
                bt.append(("neg", q, fw(q)))
        for q in PS[c]["ev"]:
            bt.append(("st", q, fw(q)))
        for k, z in (("lo", LO), ("dn", DN)):
            for q in z.get(c, []):
                bt.append((k, q, fw(q)))
        S2 = {q: (PX[c][q] + PX[c][q - 1]) / 2 for q in PX[c] if q - 1 in PX[c]}
        for q in _pstab({q: _pct(S2[q], S2[q - 4]) for q in sorted(S2) if q - 4 in S2})["ev"]:
            bt.append(("s2", q, fw(q)))
        prev = None
        for q in qs:
            if any(0 <= q - e < 4 for e in PS[c]["ev"]) and any(0 <= q - e < 4 for e in BE.get(c, [])) and (prev is None or q - prev >= 8):
                bt.append(("both", q, fw(q)))
                prev = q
    pr = lambda x: "無虧損" if x["pr"] is None else f"{x['pr']:.2f}" if x["pr"] < 20 else "&gt;20"

    def cells(a):
        x = _bt_stat(a)
        return "<td>0</td>" + "<td>—</td>" * 4 if not x else f"<td>{x['n']}</td>{_td(x['avg'])}<td>{x['win']:.0f}%</td><td><b>{pr(x)}</b></td>{_td(x['p10'])}"

    def brief(a):
        x = _bt_stat(a)
        return "<td>—</td>" if not x else f"<td>{x['avg']:+.1f}%・{x['win']:.0f}%・{pr(x)}({x['n']} 筆)</td>"
    big = ""
    for h, n1 in ((4, "1 年"), (12, "3 年")):
        big += (f"<div class=bh>下一季買進,持有 {n1} <small style='font-weight:400;color:#888'>往右滑看前後段</small></div><div class=w><table class=bt><tr>"
                + "".join(f"<th>{x}</th>" for x in ["當時的狀態", "筆數", "平均", "勝率", "賺賠比", "最差一成", "前段 ~2019", "後段 2020~"]) + "</tr>")
        for k, g in (("all", "全部(對照)"), ("neg", "還在年跌就買"), ("dn", "年跌,量還在減"), ("lo", "◆ 低點訊號(年跌,量回升)"), ("st", "🟢 價格回穩"), ("s2", "價格回穩(兩季平均)"), ("both", "⭐ 價格+房仲都回穩")):
            r = [(q, f[h]) for t, q, f in bt if t == k and h in f]
            big += f"<tr{' class=hg' if k in ('st', 'lo') else ''}><td>{g}</td>{cells([v for _, v in r])}{brief([v for q, v in r if q < 2020 * 4])}{brief([v for q, v in r if q >= 2020 * 4])}</tr>"
        big += "</table></div>"
    # 鄉鎮市區:進出場各用兩季平均價,避免單季跳動
    db = []
    for c in DT:
        for x in DT[c].values():
            P = x["p"]
            two = lambda q: (P[q] + P[q + 1]) / 2 if q in P and q + 1 in P else None
            for q in x["y"]:
                f = {h: two(q + 1 + h) / two(q + 1) - 1 for h in (4, 12) if two(q + 1) and two(q + 1 + h)}
                db += [(k, q, f) for k, ok in (("all", True), ("neg", x["y"][q] < 0), ("st", q in x["s"]["ev"])) if ok]
    nd = sum(len(v) for v in DT.values())
    for h, n1 in ((4, "1 年"), (12, "3 年")):
        big += (f"<div class=bh>鄉鎮市區({nd} 區),持有 {n1}</div><div class=w><table class=bt><tr>"
                + "".join(f"<th>{x}</th>" for x in ["當時的狀態", "筆數", "平均", "勝率", "賺賠比", "最差一成", "前段 ~2019", "後段 2020~"]) + "</tr>")
        for k, g in (("all", "全部(對照)"), ("neg", "還在年跌就買"), ("st", "🟢 鄉鎮價格回穩")):
            r = [(q, f[h]) for t, q, f in db if t == k and h in f]
            big += f"<tr{' class=hg' if k == 'st' else ''}><td>{g}</td>{cells([v for _, v in r])}{brief([v for q, v in r if q < 2020 * 4])}{brief([v for q, v in r if q >= 2020 * 4])}</tr>"
        big += "</table></div>"
    z = _bt_stat([f[4] for t, q, f in bt if t == "st" and 4 in f])
    zs = "" if not z else f"<small>價格回穩,持有 1 年:勝率 {z['win']:.0f}%・賺賠比 {pr(z)}・平均 {z['avg']:+.1f}%・{z['n']} 筆</small>"
    html_ = f"""<div class=cd id=stc><h3>📍 各縣市回穩總表:價格 × 房仲</h3>
<div class=hint>👉 點縣市,下面展開走勢圖和各區狀況;再點一次收起</div>
<div class=sl><div><b style="color:#1565c0">◆ 低點訊號(近一年出現:房價年跌,成交量先回升)</b>{"".join(f"<button type=button class=cb data-c={c}>{c} <small>{qn(LO[c][-1])}</small></button>" for c in lows) or "<span class=no>目前沒有</span>"}</div><div><b class=rgrn>⭐ 兩邊都回穩</b>{nm(both)}</div><div><b class=rorg>👀 價格回穩、房仲觀察中</b>{nm(near)}</div><div><b style="color:#176b39">🏠 只有價格回穩</b>{nm(ponly)}</div>
<div><b style="color:#176b39">🏢 只有房仲回穩</b>{nm(bonly)}</div><div><b style="color:#a61b1b">🔻 價格還在跌或跌幅還大</b>{nm(bad)}</div></div>
<div id=mh></div><div id=mbox hidden><button type=button id=mx>✕ 收起</button><h3 id=mt></h3><div class=rd id=mr></div><svg id=msv viewBox="0 0 760 260"></svg>
<div class=lg><span><i style="background:#e67e22;height:3px;vertical-align:4px"></i>中古屋單價年增</span><span><i style="background:#5a32a3;height:3px;vertical-align:4px"></i>房仲家數年增</span><span><b style="color:#1e8449">● 回穩</b>　<b style="color:#ef7d00">● 待觀察</b>　<b style="color:#d32f2f">● 在跌</b>　<b style="color:#1565c0">◆ 低點訊號</b></span></div>
<div id=dl></div></div>
<div class=hint style="margin:10px 0 4px">👉 點縣市,表格上方展開走勢圖和各區狀況,再點一次收起。縣市下面的小字是有幾個鄉鎮市區回穩、待觀察、在跌</div>
<div class=w><table class=st id=stt>{_th(['縣市', f'價格({qn(lq)})', f"房仲({info['lab']})"])}{rows}</table></div>
<div class=sl><div><b style="color:#555">區域(只看房仲家數)</b>{ar}</div></div>
<div class=nt><b>價格回穩</b> = 屋齡 3 年以上中古屋單價,年跌最深超過 {PR_DEEP:.0f}%,之後縮小 {PR_BACK:.0f} 個百分點以上或轉正,而且現在年跌小於 {-PR_CAP:.0f}%。<b>房仲回穩</b> = 家數年減最深超過 {ST_DEEP:.0f}%,縮小 {ST_BACK:.0f} 個百分點以上,連續 {ST_HOLD} 個月。
<b>鄉鎮市區</b>單季跳動大,改用兩季平均、年跌最深超過 {DT_DEEP:.0f}% 才算;每季成交不到約 {DT_MIN} 筆的區不判斷。箭頭是這波最深 → 現在。回穩代表不再變糟,不是保證會漲。<br><b>◆ 低點訊號</b> = 中古屋單價近兩季平均比一年前低,但移轉棟數近兩季已經比一年前多。標在第一次出現的那一季。<b>它不是最低點</b>:過去大約三次有一次,一年內還會再跌更深。</div></div>
<details class="cd rb" id=pbt><summary><b>🧪 回測:價格回穩之後,房價怎麼走</b>{zs}</summary>{_deal_bt_html()}{big}
<div class=nt><b>◆ 低點訊號:</b>年跌時等成交量回升再買,1 年成績比量還在減時好;但筆數少,2020 年後只有個位數。<br><b>怎麼看:</b>等價格回穩再買,1 年成績比平常好,也比還在跌就買好;抱 3 年就和平常差不多。<b>但要打折看:</b>單價中位數每季會跳動,改用兩季平均消掉跳動後,優勢就不見了。兩邊都回穩的只有個位數筆數,成績和平常差不多。<b>鄉鎮市區的回穩也沒有比平常好</b>,用來看哪裡不再變糟,不要當買點。<br>
<b>算法:</b>{len(PX)} 縣市每季中古屋單價中位數,訊號出現後下一季進場。成交太少的縣市不納入。兩邊都回穩 = 價格和房仲在一年內先後回穩。未扣交易稅費。<br>以上是歷史統計/回測,不是投資建議。</div></details>
"""
    # --- 小圖資料
    q0 = min(min(y) for y in PY.values())
    q1 = max(lq, info["last"] // 3)
    ax = [qn(q) for q in range(q0, q1 + 1)]
    if (q1 + 1) * 3 - 1 > info["last"]:
        ax[-1] = info["lab"]
    js = {}
    for c in M:
        S = info["ss"].get(c, {})
        by = []
        for q in range(q0, q1 + 1):
            m = min(q * 3 + 2, info["last"])
            by.append(round(_pct(S[m], S[m - 12]), 2) if m in S and S.get(m - 12) else None)
        js[c] = {"lo": [q - q0 for q in LO.get(c, [])], "v": [None if VY.get(c, {}).get(q) is None else round(VY[c][q], 1) for q in range(q0, q1 + 1)], "p": [None if PY.get(c, {}).get(q) is None else round(PY[c][q], 2) for q in range(q0, q1 + 1)], "b": by,
                 "pe": [[q - q0, z] for q, z in (_marks(PY[c]) if c in PS else [])], "be": [[m // 3 - q0, "g"] for m in (ts[c]["ev"] if c in ts else []) if m // 3 >= q0] + ([[info["last"] // 3 - q0, "o"]] if c in info["watch"] else [])}
    od = {"g": 0, "o": 1, "r": 2, "n": 3}
    tj = {c: [[t, *x["st"], [None if x["y"].get(q) is None else round(x["y"][q], 1) for q in range(q0, q1 + 1)], [[q - q0, z] for q, z in _marks(x["y"], DT_DEEP)], int(x["vol"] < 50)]
              for t, x in sorted(DT[c].items(), key=lambda a: (od[a[1]["st"][0]], -a[1]["vol"]))] for c in DT}
    return html_, {"loq": {c: LO[c] for c in LO}, "ax": ax, "t": tj, "c": js, "m": {c: M[c][0][0] for c in M}, "d": (both + near + ponly + order)[0]}, {c: _marks(PY[c]) for c in PS}


SIX = ["臺北市", "新北市", "桃園市", "臺中市", "臺南市", "高雄市"]


def _norm(t):
    import unicodedata
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", t or "")).lower()


def _builder(t):
    """起造人 → 顯示用建商名;自然人合併成「個人起造」"""
    a = re.split(r"[,\uff0c、;\uff1b/\n]", (t or "").strip())[0]
    a = re.sub(r"[(\uff08].*?[)\uff09]", "", a)
    a = re.sub(r"等\s*[\d一二三四五六七八九十]+\s*[人名位].*$", "", a).strip()
    if not a:
        return "未填"
    if len(a) <= 4 and not re.search(r"公司|建設|營造|開發|建築|銀行|中心|信託", a):
        return "個人起造"
    a = re.sub(r"\s*(負責人|代表人).*$", "", a)
    a = re.sub(r"[?？]", "□", a.replace("\uf6e2", "·"))
    if a.startswith("聯□建設"):
        return "聯悦建設"
    a = a.replace("豐□建設", "豐滙建設")
    return re.sub(r"(股份|股分|股費)?(有限)?(公司.*)?$", "", re.sub(r"\s+", "", a)).strip() or a


# 建商集團:只收「至少兩份公開資料都列入、說法沒有衝突」的公司(2026-12-27 比對)。市場整理,不是官方名單。
# 寶佳:房感、果仁家、喬王筆記、富盛地產;興富發:房感、喬王筆記;金駿營造:經濟日報、工商時報;富宇:591 建案頁、喬王筆記、經濟日報;麗寶:今周刊、聯合報、喬王筆記
# 刻意不合併:皇普、大華、佳茂(各家說法不同)、鴻邑(查證不是寶佳);茂德只有一份資料
_J = lambda pre, t: [pre + x + "建設" for x in t]
GROUPS = {"寶佳集團": _J("寶", "佳誠欣") + _J("佳", "瑞陞展泰群晟福昂順鋐鏵昕瓚友峻") + _J("合", "遠康嘉陽新謙登硯雄展磊") + _J("和", "峻瑞耀毅築宜洲紘發境") + _J("勝", "旺華麗美興發")
          + _J("益", "欣展騏翔") + _J("鴻", "築灃承廣") + _J("協", "和勝閎")
          + _J("", ["櫻花", "誠佳", "傳佳", "興築", "鼎佳", "築禾", "泓瑞", "悅佳", "偉築", "聚佳", "秉和", "新大", "富來", "昕暉", "弘峻", "鵬躍"]),
          "興富發集團": ["興富發建設", "潤隆建設", "博元建設", "齊裕營造", "金駿營造"],
          "富宇集團": ["富宇建設", "富宇地產", "盛大建設", "盛亞建設", "盛裕建設"],
          "麗寶集團": ["麗寶建設", "麗源建設", "廣春成建設", "名軒開發", "鵬程開發", "鵬程建設", "福容開發", "寶贊開發事業"]}
GROUP_OF = {c: g for g, v in GROUPS.items() for c in v}


NEAR = [("mrt", "🚇", "捷運站", 1), ("tra", "🚆", "台鐵", 1), ("hsr", "🚄", "高鐵", 1), ("park", "🌳", "公園", 2), ("ele", "🏫", "國小", 1), ("jun", "🏫", "國中", 1),
        ("sen", "🏫", "高中職", 1), ("uni", "🎓", "大專院校", 1), ("mall", "🏬", "商場百貨", 1), ("px", "🛒", "全聯", 1), ("sup", "🛒", "其他超市量販", 1), ("conv", "🏪", "超商", 2), ("mrc", "🚧", "興建中捷運", 1),
        ("lib", "📚", "圖書館", 1), ("spt", "🏃", "運動場", 1), ("nsc", "🏋️", "國民運動中心", 1), ("art", "🎨", "美術館", 1), ("cul", "🎭", "文化中心", 1), ("dom", "🏟️", "巨蛋", 1)]


def _near(geo, poi, used):
    """建案座標 × 周邊設施 → {編號: {g:[緯,經,精度], n:[[類別序, 名稱, 公尺, 緯, 經]], c:{類別序: 500 公尺內家數}}}"""
    import math
    G = {}
    for k, v in poi.items():                                  # 0.02 度網格,加快找最近
        for a, b, n, *e in v:
            G.setdefault(k, {}).setdefault((a // 2000, b // 2000), []).append((a / 1e5, b / 1e5, n, *e))
    out = {}
    for i in used:
        g = geo.get(i)
        if not g or not g[2]:
            continue
        la, lo, _p, *_ = g
        kx, ky = 111320 * math.cos(math.radians(la)), 110950
        ca, cb = int(la * 1e5) // 2000, int(lo * 1e5) // 2000
        N, C = [], {}
        for z, (k, _i, _n, m) in enumerate(NEAR):
            if k not in G:
                continue
            best, ring = [], 0
            while ring <= (1 if k in CIV else 12):            # 運動、藝文類只看附近,檔案才不會太大
                for a in range(ca - ring, ca + ring + 1):
                    for b in range(cb - ring, cb + ring + 1):
                        if max(abs(a - ca), abs(b - cb)) == ring:
                            best += [(math.hypot((x[1] - lo) * kx, (x[0] - la) * ky), x) for x in G[k].get((a, b), [])]
                if ring >= 1 and len([1 for d, _ in best if d < ring * 2000]) >= m:
                    break
                ring += 1
            best.sort(key=lambda t: t[0])
            seen = []
            for d, x in best:
                if len(seen) < m and d <= (2000 if k in CIV else 20000) and (k == "conv" or x[2] not in seen):
                    seen.append(x[2])
                    N.append([z, x[2], round(d), round(x[0], 5), round(x[1], 5), *x[3:]])
            C[z] = sum(d <= 500 for d, _ in best)
        out[i] = {"g": g[:3], "n": N, "c": C}
    return out


def _presale():
    """預售屋:走勢、六都推案前三名區域、建案明細、建商佔比 → 給網頁的資料"""
    rp = os.path.join(D, "house_dist_raw.json")
    if not os.path.exists(rp):
        return None
    raw = json.load(open(rp, encoding="utf-8"))
    ld = lambda f, d: json.load(open(os.path.join(D, f), encoding="utf-8")) if os.path.exists(os.path.join(D, f)) else d
    pres, case = ld("house_presale.json", {"nat": {}, "proj": {}}), ld("house_case.json", {})
    qi = lambda k: (int(k.split("S")[0]) + 1911) * 4 + int(k[-1]) - 1
    qn = lambda q: f"{q // 4}Q{q % 4 + 1}"
    al = [qi(k) for c in SIX for k in raw.get(c, {}).get("_全", {})]
    if not al:
        return None
    lq, q0 = max(al), 2013 * 4
    axq = list(range(q0, lq + 1))
    cell = lambda c, d, q: raw.get(c, {}).get(d, {}).get(f"{q // 4 - 1911}S{q % 4 + 1}") or []
    ser = lambda c, d, i, qs: [(v[i] if len(v) > i else None) if (v := cell(c, d, q)) else (0 if i == 2 and q <= lq else None) for q in qs]
    N, P = {}, {}
    N["全國"] = [sum((cell(c, "_全", q) or [0, 0, 0])[2] for c in raw) for q in axq]
    P["全國"] = [(pres["nat"].get(f"{q // 4 - 1911}S{q % 4 + 1}") or [0, None])[1] for q in axq]
    for c in SIX:
        N[c], P[c] = ser(c, "_全", 2, axq), ser(c, "_全", 5, axq)
        P[c] = [p if (n or 0) >= 30 else None for n, p in zip(N[c], P[c])]          # 不到 30 筆的季,單價不可靠,不畫
    # 建商索引、備查案
    B, bi = [], {}

    def bid(t):
        n = _builder(t)
        if n not in bi:
            bi[n] = len(B)
            B.append(n)
        return bi[n]
    CS = {c: [[d, n, bid(b), h, dt] for d, n, b, h, dt, *_ in v] for c, v in case.items()}
    GI = {}                                                  # 公司索引 → 集團索引
    for n, i in list(bi.items()):
        if n in GROUP_OF:
            g = GROUP_OF[n]
            if g not in bi:
                bi[g] = len(B)
                B.append(g)
            GI[i] = bi[g]
    last = max((r[4] for v in CS.values() for r in v), default=None)
    yr = f"{int(last[:4]) - 1}{last[4:]}" if last else None

    def pie(rows, by=0):
        """by=1:同集團的公司合併,第 4 欄列出成員 [[公司, 戶, 案]]"""
        g, mb = {}, {}
        for r in rows:
            k = GI.get(r[2], r[2]) if by else r[2]
            for x in [g.setdefault(k, [0, 0])] + ([mb.setdefault(k, {}).setdefault(r[2], [0, 0])] if k != r[2] else []):
                x[0] += r[3] or 0
                x[1] += 1
        top = sorted(g.items(), key=lambda a: (-a[1][0], -a[1][1]))[:8]
        return [sum(v[0] for v in g.values()), len(rows), [[k, *v] + ([sorted(([m, *z] for m, z in mb[k].items()), key=lambda a: -a[1])] if k in mb else []) for k, v in top], len(g)] if g else None

    def pie4(rows):
        a = [r for r in rows if r[4] > yr]
        return [pie(a), pie(rows), pie(a, 1), pie(rows, 1)]
    PIE = {}
    al6 = [r for c in SIX for r in CS.get(c, [])]
    full = len(CS) >= 20                                     # 縣市沒抓齊時不叫「全國」
    for key, rows in [("全國", [r for v in CS.values() for r in v] if full else []), ("六都", al6 if all(c in CS for c in SIX) else [])] + [(c, v) for c, v in CS.items()]:
        PIE[key] = pie4(rows) if rows else None
    for c, v in CS.items():
        by = {}
        for r in v:
            by.setdefault(r[0], []).append(r)
        for d, rows in by.items():
            PIE[f"{c}|{d}"] = pie4(rows)
    # 十大建商歷年推案(排除銀行、信託、建經等受託單位與個人)
    ys = list(range(2021, int(last[:4]) + 1)) if last else []
    g = {}
    for r in (r for v in CS.values() for r in v):
        if not re.search(r"銀行|信託|建築經理|建經|更新中心|個人起造|未填", B[r[2]]):
            x = g.setdefault(r[2], [0, 0, [0] * len(ys)])
            x[0] += r[3] or 0
            x[1] += 1
            x[2][int(r[4][:4]) - 2021] += r[3] or 0
    T10 = {"y": ys, "s": "全國" if full else "、".join(CS), "f": int(full), "r": [[k, *v] for k, v in sorted(g.items(), key=lambda a: -a[1][0])[:10]]}
    # 建案明細(近 4 季有成交)
    s4 = [f"{q // 4 - 1911}S{q % 4 + 1}" for q in range(lq, lq - 4, -1)]
    PJ, hit, tot, used = {}, 0, 0, {}
    for c, a in pres["proj"].items():
        mf = _matcher(case[c]) if c in case else (lambda d, n: None)
        for d, dd in a.items():
            L, mg = [], {}
            for n, v in dd.items():                          # 同一案用不同寫法登錄的,合成一列
                f = mf(d, n)
                mg.setdefault(("r", _uid(c, f) if len(f) >= 8 else f[1]) if f and _same(d, n, f) else ("n", _can(n) if not re.search(r"[?？]", n) else n), []).append((n, v))
            for g in mg.values():
                g.sort(key=lambda x: (bool(re.search(r"[?？]", x[0])), -sum(q[0] for q in x[1].values())))
                n, v = g[0]
                if len(g) > 1:
                    v = {}
                    for k in {k for _, x in g for k in x}:
                        z = [x[k] for _, x in g if k in x]
                        wa = lambda i, nd: None if not (y := [(q[i], q[0]) for q in z if q[i] is not None]) else round(sum(a * b for a, b in y) / sum(b for _, b in y), nd)
                        v[k] = [sum(q[0] for q in z), wa(1, 1), wa(2, 0)]
                w = [v[k] for k in s4 if k in v]
                if not w:
                    continue
                m = sum(x[0] for x in w)
                av = lambda i, r: None if not (z := [(x[i], x[0]) for x in w if x[i] is not None]) else round(sum(a * b for a, b in z) / sum(b for _, b in z), r)
                f, nm2 = mf(d, n), ""
                if f and len(g) > 1 and _same(d, n, f):
                    n = f[1]
                if f:
                    uid = _uid(c, f) if len(f) >= 8 else ""
                    if uid:
                        used[uid] = f
                    nm2 = f[1]
                    f = (bid(f[2]), f[3], uid)
                tot, hit = tot + 1, hit + bool(f)
                L.append([_name(c, n, nm2), f[0] if f else -1, (v.get(s4[0]) or [0])[0], m, av(1, 1), av(2, 0), f[1] if f else None, f[2] if f else ""])
            if L:
                PJ.setdefault(c, {})[d] = sorted(L, key=lambda x: (-x[2], -x[3]))
    if tot:
        say(f"  [house] 預售建案 {tot} 案,對到建商 {hit} 案({hit / tot:.0%})")
    # 六都推案前三名區域:有備查資料用備查戶數,否則先用預售成交筆數
    hq = lambda dt: int(dt[:4]) * 4 + (int(dt[5:7]) - 1) // 3
    t0 = 2021 * 4 + 2
    t1 = max(lq, hq(last)) if last else lq
    tq = list(range(t0, t1 + 1))
    TOP = {}
    for c in SIX:
        ds = [d for d in raw.get(c, {}) if d != "_全"]
        n4 = {d: sum((cell(c, d, q) or [0, 0, 0])[2] for q in range(lq - 3, lq + 1)) for d in ds}
        hh, cn = {}, {}
        for d, n, b, h, dt in CS.get(c, []):
            if dt > yr:
                hh[d], cn[d] = hh.get(d, 0) + (h or 0), cn.get(d, 0) + 1
        key = hh if hh else n4
        R = []
        for d in sorted(key, key=lambda d: -key[d])[:3]:
            ss = None
            if CS.get(c):
                g = {}
                for r in CS[c]:
                    if r[0] == d:
                        g[hq(r[4])] = g.get(hq(r[4]), 0) + (r[3] or 0)
                ss = [g.get(q, 0) for q in tq]
            ps = [p if (n or 0) >= 10 else None for n, p in zip(ser(c, d, 2, tq), ser(c, d, 5, tq))]
            R.append([d, hh.get(d), cn.get(d), n4.get(d, 0), ps[lq - t0], ss, [x if q <= lq else None for q, x in zip(tq, ser(c, d, 2, tq))], ps])
        TOP[c] = {"r": R, "h": int(bool(hh)), "s": sum(key.values())}
    poi = ld("house_poi.json", {"d": "", "p": {}})
    _new_poi(_civ_clean(poi["p"]))
    nr = _near(ld("house_geo.json", {}), poi["p"], used)
    for u, x in nr.items():
        x["l"] = used[u][6]
    if nr:
        say(f"  [house] 建案周邊:{len(nr)} 案有座標")
    os.makedirs("docs", exist_ok=True)
    CF, geo_ = {}, ld("house_geo.json", {})
    lt = {v: k for k, v in LETTER.items()}
    for c, v in case.items():
        CF[c] = [[_name(c, r[1]), r[0], bid(r[2]), r[3], r[4], _uid(c, r), r[6]] for r in v if len(r) >= 8]
        ex = _near(geo_, poi["p"], {_uid(c, r): r for r in v if len(r) >= 8 and _uid(c, r) not in nr})
        for r in v:
            if len(r) >= 8 and _uid(c, r) in ex:
                ex[_uid(c, r)]["l"] = r[6]
        json.dump(ex, open(f"docs/near_{lt[c]}.json", "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    json.dump(CF, open("docs/case.json", "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    json.dump({"d": poi["d"], "v": poi.get("v", 1), "k": [[a, b, c] for a, b, c, _ in NEAR], "have": [k for k in poi["p"]], "p": nr}, open("docs/near.json", "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    return {"q": [qn(q) for q in axq], "n": N, "p": P, "B": B, "g": GI, "lt": {v: k for k, v in LETTER.items()}, "pie": PIE, "pj": PJ, "tq": [qn(q) for q in tq], "top": TOP, "t10": T10, "last": last, "yr": yr, "lq": qn(lq)}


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


# 頁首快速選單:點按鈕跳到下方那一區;往下滑會固定在最上面,並標出現在看到哪一區。[顏色組, 目標(id;~開頭=找第一張含這個字的燈號卡;.開頭=class), 圖示, 名稱]
NAV = [("r", "~營建股", "🔴", "營建股"), ("r", "~房貸利率", "🚦", "房市燈號"), ("r", ".pipe", "🏗", "完工建案"), ("b", "rtc", "📈", "房價房貸"), ("b", "vsc", "📊", "成交量"), ("b", "stc", "📍", "縣市回穩"), ("b", "cnc", "🗺", "各縣市"),
       ("p", "psc", "🏘", "預售走勢"), ("p", "cxc", "📝", "預售解約"), ("p", "tpc", "🏆", "推案前三區"), ("p", "bdc", "🥧", "建商佔比"), ("p", "t10", "🏢", "十大建商"), ("p", "npc", "💰", "新案價格"), ("p", "npq", "📦", "推案量"), ("g", "bkc", "🧑‍💼", "房仲家數")]
NAV_HTML = ("""<style>#nv{position:sticky;top:0;z-index:40;box-sizing:border-box;max-width:960px;margin:0 auto 12px;background:#fff;border:1.5px solid #c9b8ec;border-radius:14px;padding:7px 8px;display:flex;gap:6px;align-items:flex-start}
#nv.st{border-radius:0 0 14px 14px;box-shadow:0 5px 16px rgba(60,40,110,.2)}#nvl{display:flex;flex-wrap:wrap;gap:6px;flex:1;min-width:0}#nv button{font:inherit;font-size:13.5px;font-weight:700;line-height:1.3;white-space:nowrap;padding:5px 10px;border-radius:999px;border:1.5px solid;cursor:pointer;background:#fff;flex:none}
#nv .r{color:#b3201a;border-color:#efb1ad;background:#fff6f5}#nv .b{color:#15569c;border-color:#aecbea;background:#f4f9ff}#nv .p{color:#5a32a3;border-color:#cdbdeb;background:#faf7ff}#nv .g{color:#1d6b3f;border-color:#a9d8ba;background:#f3fbf6}#nv .n{color:#555;border-color:#ccc}
#nv .r.on{background:#c62828;border-color:#c62828;color:#fff}#nv .b.on{background:#1a5fb4;border-color:#1a5fb4;color:#fff}#nv .p.on{background:#5a32a3;border-color:#5a32a3;color:#fff}#nv .g.on{background:#1f7a4d;border-color:#1f7a4d;color:#fff}#nvm{display:none}
.nvf{outline:3px solid #ffb300;outline-offset:3px;border-radius:14px}@media(max-width:900px){#nv{padding:6px;align-items:center}#nvl{flex-wrap:nowrap;overflow-x:auto;scrollbar-width:none;-webkit-overflow-scrolling:touch}#nvl::-webkit-scrollbar{display:none}#nv button{padding:7px 11px}#nvm{display:block}#nv.op{flex-wrap:wrap;background:#fff}#nv.op #nvl{order:3;flex:1 0 100%;flex-wrap:wrap;overflow:visible;margin-top:2px}#nv.op #nvt{margin-left:auto}}
@media(min-width:1290px){#nv,#nv.st{position:fixed;top:12px;left:8px;width:138px;max-height:calc(100vh - 24px);overflow-y:auto;scrollbar-width:thin;margin:0;flex-direction:column;align-items:stretch;gap:5px;padding:8px;border-radius:14px;box-shadow:0 3px 14px rgba(60,40,110,.13)}#nvl{flex-direction:column;flex-wrap:nowrap;gap:5px;flex:none}#nv button{text-align:left;padding:5px 10px}#nvl .gp{margin-top:6px}#nvt{text-align:center!important;margin-top:4px}#nvt:after{content:" 回頂端"}}
@media(min-width:1290px) and (max-height:640px){#nv button{padding:2px 9px;font-size:12.5px}#nvl,#nv,#nv.st{gap:3px}#nvl .gp{margin-top:3px}}</style>
<nav id=nv aria-label=快速選單><button type=button id=nvm class=n aria-expanded=false>☰ 全部</button><div id=nvl>"""
            + "".join(f"<button type=button class='{g}{' gp' if k and NAV[k - 1][0] != g else ''}' data-t='{t}'>{i} {n}</button>" for k, (g, t, i, n) in enumerate(NAV)) + """</div><button type=button id=nvt class=n title=回到最上面 aria-label=回到最上面>⬆</button></nav>
<script>document.addEventListener("DOMContentLoaded",function(){var N=document.getElementById("nv"),Lb=document.getElementById("nvl"),M=document.getElementById("nvm"),cur=null,hold=0;
function find(t){if(t[0]=="~")return [].filter.call(document.querySelectorAll("body>.al,body>.alo"),function(e){return e.textContent.slice(0,40).indexOf(t.slice(1))>=0})[0];return t[0]=="."?document.querySelector(t):document.getElementById(t)}
var L=[].map.call(Lb.children,function(b){return [b,find(b.dataset.t)]}).filter(function(x){if(!x[1])x[0].style.display="none";return x[1]});
function op(v){N.classList.toggle("op",v);M.textContent=v?"✕ 收起":"☰ 全部";M.setAttribute("aria-expanded",v)}
function mark(x){if(cur==x)return;cur=x;L.forEach(function(z){z[0].classList.toggle("on",z==x)});if(x&&Lb.scrollWidth>Lb.clientWidth)Lb.scrollTo({left:x[0].offsetLeft-Lb.offsetLeft-(Lb.clientWidth-x[0].offsetWidth)/2,behavior:"smooth"})}
function to(e){return Math.max(0,e.getBoundingClientRect().top+scrollY-(sd()?0:N.offsetHeight)-10)}
function sd(){return getComputedStyle(N).position=="fixed"}
L.forEach(function(x){x[0].onclick=function(){op(false);var e=x[1];if(e.tagName=="DETAILS")e.open=true;mark(x);hold=Date.now()+1200;scrollTo({top:to(e),behavior:"smooth"});setTimeout(function(){if(Math.abs(to(e)-scrollY)>6)scrollTo({top:to(e)})},900);e.classList.add("nvf");setTimeout(function(){e.classList.remove("nvf")},1900)}});
M.onclick=function(){op(!N.classList.contains("op"))};document.getElementById("nvt").onclick=function(){op(false);scrollTo({top:0,behavior:"smooth"})};
addEventListener("keydown",function(e){if(e.key=="Escape")op(false)});
var q=0;function sc(){q=0;var f=sd();N.classList.toggle("st",!f&&N.getBoundingClientRect().top<=0&&scrollY>0);if(Date.now()<hold)return;var y=(f?0:N.offsetHeight)+40,c=null;if(f?scrollY>40:N.classList.contains("st"))L.forEach(function(x){if(x[1].getBoundingClientRect().top<=y)c=x});mark(c)}
addEventListener("scroll",function(){if(!q)q=requestAnimationFrame(sc)},{passive:true});addEventListener("resize",sc);sc()});</script>""")


def _cxl_html():
    """預售屋解約(公布統計版)→ 卡片 HTML;沒有資料檔就不顯示"""
    p = os.path.join(D, "house_cancel.json")
    if not os.path.exists(p):
        return ""
    J = json.load(open(p, encoding="utf-8"))
    e = html.escape
    td = lambda v, t: "<td data-v='' style='color:#aaa'>尚無</td>" if v is None else f"<td data-v='{v}'>{t}</td>"      # data-v 給表頭排序用
    n = lambda v: td(v, "" if v is None else f"{v:,}")
    a = lambda v: td(v, "" if v is None else f"{v:,.1f} 億")
    C, S, Y = J["case"], J["same"], J["years"]
    ks = [k for k in C if k != "全國"]
    top = max(ks, key=lambda k: C[k][-1])
    ct = "".join(f"<tr><td>{k}</td>" + "".join(n(x) for x in C[k])
                 + (lambda z: n(z[0]) + td(z[1], f"<span class=up>+{z[1] or 0:.0f}%</span>"))(J["ytd"].get(k) or [None, None]) + "</tr>"
                 for k in ["全國"] + sorted(ks, key=lambda k: -C[k][-1]))
    dt = "".join(f"<tr><td>{e(c)}{e(d)}</td>{n(y)}</tr>" for c, d, y in J["dist"])
    d2 = "".join(f"<tr><td>{e(c)}{e(d)}</td>{n(t)}{a(m)}</tr>" for c, d, t, m in J["dist2"])
    AM = {"全國": S["amt"], **J["amt"]}
    at = "".join(f"<tr><td>{k}</td>{a(v[0])}{a(v[1])}{a(v[2])}" + td(round((v[2] / v[0] - 1) * 100, 1), f"<span class=up>+{(v[2] / v[0] - 1) * 100:.0f}%</span>") + "</tr>" for k, v in [("全國", AM["全國"])] + sorted(J["amt"].items(), key=lambda z: -z[1][2]))
    zt = "".join(f"<tr><td>{e(z)}<br><small>{e(d)}</small></td>{n(t)}{a(m)}</tr>" for z, d, t, m in J["zone"])
    bt = "".join(f"<tr><td><b>{e(b)}</b><br><small>{e(t)}</small></td>{n(c)}{a(None)}</tr>" for b, c, t in J["builder"])
    pt = "".join(f"<tr><td><b>{e(k)}</b><br><small>{e(b)}{'・' + e(w) if w else ''}</small></td>{n(c)}</tr>" for k, w, b, c in J["proj"])
    rt = "".join(f"<tr><td>{y}</td>{n(c)}{td(r, str(r) + '%')}</tr>" for y, c, r in J["rate"])
    sr = "".join(f"<li>{e(k)}:<a href='{u}' target=_blank rel=noopener>{e(t)}</a></li>" for k, t, u in J["src"])
    dj = json.dumps({"y": Y, "c": C, "s": S, "a": AM, "n": {"全國": S["case"], **J["scase"]}}, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return """<style>.cxg{display:grid;grid-template-columns:1fr 1fr;gap:6px 18px;font-size:13.5px}#cxc .cxw td:first-child{white-space:normal!important}@media(max-width:620px){.cxg{grid-template-columns:1fr}}</style><div class=cd id=cxc><h3>📝 預售屋解約:全國、縣市、鄉鎮市區、建商</h3>
<div class=k><div><small>2026 年 1~10 月</small><b>@N@ 件</b><small>2025 全年 @P@ 件</small></div><div><small>解約金額(1~10 月)</small><b>@A@ 億</b><small>去年同期 @B@ 億</small></div><div><small>最多的縣市</small><b>@T@</b><small>@TN@ 件</small></div></div>
<div class=md id=cxm style="margin-top:8px"><span data-m=c class=on>件數</span><span data-m=a>金額(億元)</span></div><div class=chips id=cxh></div><div class=rd id=cxr></div><svg id=cxs viewBox="0 0 760 300"></svg>
<div class=hint style="margin-top:4px">👉 點縣市可以開關線條;點圖看每年數字;表頭可以排序。金額的 2025 年只有全國有公布</div>
<h3 style="margin-top:10px">🗺 縣市:件數</h3><div class=w><table class=st><tr><th>縣市</th>@YH@<th>2026 到<br>11/12</th><th>比去年<br>同期</th></tr>@CT@</table></div>
<h3 style="margin-top:12px">💰 縣市:解約金額(每年 1~10 月)</h3><div class=w><table class=st><tr><th>縣市</th><th>2024</th><th>2025</th><th>2026</th><th>2026 比 2024</th></tr>@AT@</table></div>
<h3 style="margin-top:12px">📍 解約較多的鄉鎮市區</h3><div class=cxg><div><b>今年(2026 到 11/12)</b><div class=w><table class=st><tr><th>鄉鎮市區</th><th>件數</th></tr>@DT@</table></div></div><div><b>累計(2023 年 7 月起,2026/12 公布)</b><div class=w><table class=st><tr><th>鄉鎮市區</th><th>件數</th><th>金額</th></tr>@D2@</table></div></div></div><div class=hint style="margin-top:4px">兩張表的整理單位和截止日不同,只看排名和大小,不要相減。</div>
<details class=rb style="margin-top:10px"><summary><b>🏗 解約最多的 10 個重劃區</b></summary><div class=w><table class=st><tr><th>重劃區</th><th>件數</th><th>金額</th></tr>@ZT@</table></div><div class=hint style="margin-top:4px">2023 年 7 月起累計,2026/12 公布</div></details>
<h3 style="margin-top:12px">🏢 建商和建案</h3><div class="w cxw"><table class=st><tr><th>建商/集團</th><th>件數</th><th>解約金額</th></tr>@BT@</table></div>
<div class="w cxw" style="margin-top:8px"><table class=st><tr><th>解約最多的建案(2026)</th><th>件數</th></tr>@PT@</table></div>
<div class=nt style="margin-top:6px"><b>建商部分目前只有興富發集團有公布件數</b>,其他建商沒有可靠的公開統計,所以沒有排名。案子多的建商,解約件數本來就會比較多,不能只看件數。</div>
<details class=rb style="margin-top:10px"><summary><b>📊 哪一年買的最常解約(解約率)</b></summary><div class=w><table class=st><tr><th>簽約年度</th><th>已解約</th><th>解約率</th></tr>@RT@</table></div><div class=hint style="margin-top:4px">解約率 = 那一年簽約、後來解約的件數 ÷ 那一年的成交件數。2025、2026 年簽約的時間還短,之後可能再增加。</div></details>
<div class=nt><b>這裡是公布統計整理版,不是逐筆資料</b>,更新到 @D@。「尚無」是沒有找到公布數字,不是 0 件。各單位的截止日和算法不同,件數會有小差距,不要跨欄相加。金額是<b>原本的成交總價</b>,不是違約金。解約原因很多,也包括換戶、改約。</div>
<details class=rb style="margin-top:8px"><summary><b>🔗 資料來源</b></summary><ul style="font-size:12.5px;line-height:1.7;margin:6px 0;padding-left:20px">@SR@</ul></details></div>
<script>(function(){var J=@DJ@,COL={"全國":"#222","臺北市":"#c0392b","新北市":"#e67e22","桃園市":"#16a085","新竹縣市":"#d6569b","臺中市":"#2e86c1","臺南市":"#8e44ad","高雄市":"#b7950b"},on={},M="c",sv=document.getElementById("cxs"),R=document.getElementById("cxr"),H=document.getElementById("cxh"),NS="http://www.w3.org/2000/svg",pin=-1;
Object.keys(J.c).forEach(function(k){on[k]=k!="全國";var b=document.createElement("span");b.textContent=k;b.style.borderColor=b.style.color=COL[k];b.className=on[k]?"":"off";b.onclick=function(){on[k]=!on[k];b.className=on[k]?"":"off";dr()};H.appendChild(b)});
function el(t,a,x){var e=document.createElementNS(NS,t);for(var k in a)e.setAttribute(k,a[k]);if(x!=null)e.textContent=x;sv.appendChild(e);return e}
function dr(){var nar=(sv.parentNode.clientWidth||760)<600,W=nar?400:760,Hh=nar?270:300,L=44,Rr=nar?60:74,T=16,B=26;sv.innerHTML="";sv.setAttribute("viewBox","0 0 "+W+" "+Hh);
var xs=M=="c"?J.y:J.s.label,Z=M=="c"?J.c:J.a,S=Object.keys(J.c).filter(function(k){return on[k]&&Z[k]}).map(function(k){return [k,Z[k]]}),n=xs.length,mx=Math.max.apply(null,S.reduce(function(a,s){return a.concat(s[1])},[1])),st=[50,100,200,250,500,1000,2000].filter(function(s){return mx/s<=5})[0]||1000,hi=Math.ceil(mx/st)*st;
var X=function(i){return L+14+i*(W-L-Rr-14)/(n-1)},Y=function(v){return Hh-B-v/hi*(Hh-T-B)};
for(var v=0;v<=hi;v+=st){el("line",{x1:L,x2:W-Rr,y1:Y(v),y2:Y(v),stroke:"#eee"});el("text",{x:L-5,y:Y(v)+3.5,"font-size":10.5,fill:"#888","text-anchor":"end"},v.toLocaleString())}
xs.forEach(function(t,i){el("text",{x:X(i),y:Hh-8,"font-size":nar?10:11,fill:"#666","text-anchor":"middle"},t)});
var g=el("line",{x1:0,x2:0,y1:T,y2:Hh-B,stroke:"#999","stroke-dasharray":"3 3",visibility:"hidden"}),lb=[];
S.forEach(function(s){var c=COL[s[0]],P=s[1].map(function(v,i){return v==null?null:[X(i),Y(v)]}),pv=-1;P.forEach(function(p,i){if(!p)return;if(pv>=0){var a={x1:P[pv][0],y1:P[pv][1],x2:p[0],y2:p[1],stroke:c,"stroke-width":2.4};if(i-pv>1||M=="c"&&i==n-1)a["stroke-dasharray"]="5 4";el("line",a)}pv=i});
P.forEach(function(p,i){if(p)el("circle",{cx:p[0],cy:p[1],r:4,fill:i==n-1&&M=="c"?"#fff":c,stroke:c,"stroke-width":2})});lb.push([P[n-1][1],s[0],c])});
lb.sort(function(a,b){return a[0]-b[0]});for(var i=1;i<lb.length;i++)lb[i][0]=Math.max(lb[i][0],lb[i-1][0]+13);var ov=lb.length?lb[lb.length-1][0]-(Hh-B):0;if(ov>0)lb.forEach(function(z){z[0]-=ov});for(i=lb.length-2;i>=0;i--)lb[i][0]=Math.min(lb[i][0],lb[i+1][0]-13);
lb.forEach(function(z){el("text",{x:W-Rr+9,y:z[0]+4,"font-size":nar?11.5:12.5,"font-weight":700,fill:z[2]},z[1])});
function sh(i){g.setAttribute("x1",X(i));g.setAttribute("x2",X(i));g.setAttribute("visibility","visible");R.innerHTML="<b>"+xs[i]+"</b>　"+(S.length?(function(){var G=S.filter(function(s){return s[1][i]!=null}).sort(function(a,b){return b[1][i]-a[1][i]});return G.length?G.map(function(s){return "<span style='color:"+COL[s[0]]+";font-weight:700;white-space:nowrap'>"+s[0]+" "+s[1][i].toLocaleString()+(M=="c"?"":" 億")+"</span>"+(M=="a"?"<small>("+J.n[s[0]][i].toLocaleString()+" 件)</small>":"")}).join("、"):"這一年縣市金額沒有公布,請點「全國」看總數"})():"請點上面的縣市")}
sv.onpointermove=sv.onpointerdown=function(e){var r=sv.getBoundingClientRect(),x=(e.clientX-r.left)/r.width*W,b=0;for(var i=1;i<n;i++)if(Math.abs(X(i)-x)<Math.abs(X(b)-x))b=i;sh(b)};sh(n-1)}
document.querySelectorAll("#cxm span").forEach(function(b){b.onclick=function(){M=b.dataset.m;document.querySelectorAll("#cxm span").forEach(function(x){x.className=x==b?"on":""});dr()}});R.style.minHeight=innerWidth<620?"80px":"56px";
if(document.readyState=="loading")document.addEventListener("DOMContentLoaded",dr);else dr();var w0=innerWidth;addEventListener("resize",function(){if(innerWidth!=w0){w0=innerWidth;dr()}})})();</script>""".replace("@N@", f"{C['全國'][-1]:,}").replace("@P@", f"{C['全國'][-2]:,}").replace("@A@", f"{S['amt'][-1]:,.1f}").replace("@B@", f"{S['amt'][-2]:,.1f}").replace("@TN@", f"{C[top][-1]:,}").replace("@T@", top) \
        .replace("@YH@", "".join(f"<th>{y.replace('(', '<br><small>').replace(')', '</small>')}</th>" for y in Y)).replace("@CT@", ct).replace("@AT@", at).replace("@DT@", dt).replace("@D2@", d2).replace("@ZT@", zt).replace("@BT@", bt).replace("@PT@", pt).replace("@RT@", rt).replace("@SR@", sr) \
        .replace("@DJ@", dj).replace("@D@", J["asof"].replace("-", "/"))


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

    # --- 各縣市表:每月移轉(內政部統計查詢網)+ 實價登錄(單價、預售);缺的部分用快照
    dq, DIST, CR = _dist_summary()
    yoy = dict((c, v) for c, v in snap["cnty_yoy"]["rows"])

    def _n(v, d=0):
        return f"<td data-v='{'' if v is None else v}'>{'—' if v is None else (f'{v:,.{d}f}' if d else f'{int(v):,}')}</td>"
    have_m = bool(cv) and len(cv) >= 13
    if have_m:
        L = cv[-1]
        ly, lmm = int(L["ym"][:4]), int(L["ym"][5:])
        P = {r["ym"]: r for r in cv}
        pmk = f"{ly if lmm > 1 else ly - 1}-{lmm - 1 if lmm > 1 else 12:02d}"
        pyk = f"{ly - 1}-{lmm:02d}"
    cols = ["縣市"]
    if have_m:
        cols += [f"移轉棟數 {ly}/{lmm:02d}", "月增", "年增", f"1~{lmm}月累計年增"]
    else:
        cols += [f"移轉年增({snap['cnty_yoy']['期間']})"]
    if CR:
        cols += [f"成交筆數 {dq}", "季增", "年增", "單價中位(萬/坪)", "單價年增", "預售筆數", "預售年增"]
    rows = []
    for c in CNTY:
        t = f"<tr><td data-n={c} @@{c}@@>{c}##{c}##</td>"
        if have_m:
            n = _num(L.get(c))
            a = sum(_num(r.get(c)) or 0 for r in cv if r["ym"].startswith(f"{ly}-"))
            b = sum(_num(r.get(c)) or 0 for r in cv if r["ym"].startswith(f"{ly - 1}-") and int(r["ym"][5:]) <= lmm)
            t += _n(n) + _td(_pct(n, _num(P.get(pmk, {}).get(c)))) + _td(_pct(n, _num(P.get(pyk, {}).get(c)))) + _td(_pct(a, b))
        else:
            t += _td(yoy.get(c))
        if CR:
            r = CR.get(c) or [None] * 7
            t += _n(r[0]) + _td(r[1]) + _td(r[2]) + _n(r[3], 1) + _td(r[4]) + _n(r[5]) + _td(r[6])
        rows.append(t + "</tr>")
    cn_title = "各縣市房市" + ("(每月移轉 + 實價登錄,自動更新)" if have_m else "(實價登錄自動更新;移轉為快照)" if CR else f"建物買賣移轉年增率 {snap['cnty_yoy']['期間']}")
    cn_tbl = _th(cols) + "".join(rows)
    cn_note = ("<div class=nt>" + ("移轉棟數:內政部建物所有權登記(買賣),每月。" if have_m else f"移轉年增:{snap['cnty_yoy']['來源']}(手動快照)。")
               + ("成交筆數、單價、預售:內政部實價登錄,每季;住宅用途、有建物的買賣,單價含車位攤算。實價登錄最近一季之後還會補登,筆數會再增加一些。" if CR else "")
               + "</div>")
    ca = snap["cathay"]
    ca_tbl = _th(["地區", "萬/坪", "季增", "年增"]) + "".join(f"<tr><td>{c}</td><td data-v={p}>{p:.2f}</td>{_td(q, 2)}{_td(yy, 2)}</tr>" for c, p, q, yy in ca["rows"])
    p5 = snap["presale591"]

    RQ = _rate_q(rate)
    oq, oh = _old_price([c for c in cities if c != "全國"])
    rd = dict(rate)
    l3 = [(k, v, rd.get(f"{int(k[:4]) - 1}{k[4:]}")) for k, v in rate[-3:]]
    dr3 = None if any(p is None for _, _, p in l3) else sum(v - p for _, v, p in l3) / 3       # 最近 3 個月平均 − 一年前同 3 個月平均
    low = dr3 is not None and dr3 <= RATE_LOW
    r_tag = ("<span class=rlow>🔔 比一年前低</span>" if low else "") + (
        "" if dr3 is None else f"<small>近 3 個月平均比一年前{'低' if dr3 < 0 else '高'} {abs(dr3):.2f} 個百分點</small>")
    bt_card, bt_sum = _bt_html(_rate_bt(RQ))
    # --- 最上方燈號:近 3 個月平均比一年前低 0.05 個百分點以上 → 紅燈 + 該做的事;連續幾個月用同一條件往回數
    def _d3(i):
        w = rate[i - 2:i + 1]
        p = [rd.get(f"{int(k[:4]) - 1}{k[4:]}") for k, _ in w]
        return None if i < 2 or None in p else sum(v for _, v in w) / 3 - sum(p) / 3
    run, i = 0, len(rate) - 1
    while i >= 2 and (x := _d3(i)) is not None and x <= RATE_LOW:
        run, i = run + 1, i - 1
    if low:
        alert = f"""<div class=al data-go=rtc><div class=alh><span class=dot></span>房貸利率下降中:可以開始準備買房</div>
<div class=als>近 3 個月平均比一年前低 <b>{abs(dr3):.2f}</b> 個百分點・已連續亮 {run} 個月・資料到 {rate[-1][0].replace('-', '/')}</div>
<ol><li><b>要自住的</b>:開始看屋、議價,同時找 3 家以上銀行比利率和成數</li>
<li><b>已有房貸的</b>:拿新利率跟原銀行談降息,或比較轉貸(記得算違約金和手續費)</li>
<li><b>出價前先試算</b>:利率再升 1 個百分點,月付金還付得起才買</li>
<li><b>不要追價</b>:燈亮代表環境轉好,不代表每個地區都會漲,先看該縣市的量和價</li></ol>
{bt_sum}</div>"""
    elif dr3 is not None:
        alert = (f"<div class=alo data-go=rtc><span class=dot></span>房貸利率燈號:未亮。近 3 個月平均比一年前{'低' if dr3 < 0 else '高'} {abs(dr3):.2f} 個百分點,"
                 f"要低 {abs(RATE_LOW):.2f} 以上才亮紅燈</div>")
    else:
        alert = ""
    bk_card, bk_lamp, bk_js, bk_info = _broker_html()
    st_card, st_js, pev = _stable_html(bk_info)
    ps_js = _presale()
    oi = {q: i for i, q in enumerate(oq)}
    oe = {c: [[oi[k], z] for q, z in pev.get(c, []) if (k := f"{q // 4}Q{q % 4 + 1}") in oi] for c in oh}
    alert += bk_lamp + _pv_lamps()
    import re
    ptag = {"g": ("g", "價格回穩"), "o": ("o", "價格待觀察"), "r": ("r", "價格在跌")}

    def _tags(m):
        c = m.group(1)
        a = [x for x in (ptag.get((st_js.get("m") or {}).get(c)), BK_TAG.get(c)) if x]
        return ("<br>" + "".join(f"<span class='sc {k} ctg'>{t}</span>" for k, t in a)) if a else ""
    cn_tbl = re.sub(r"##(.+?)##", _tags, re.sub(r" @@.+?@@", "", cn_tbl))
    lo_i = {c: [oi[k] for q in st_js.get("loq", {}).get(c, []) if (k := f"{q // 4}Q{q % 4 + 1}") in oi] for c in oh}
    js = json.dumps({"vp": _vol_price(), "vm": [list(x) for x in _vol_marks().values()], "lo": lo_i, "bk": bk_js, "st": st_js, "ps": ps_js, "oe": oe, "q": Q, "h": H, "oq": oq, "oh": oh, "v": vol, "rq": RQ, "low": RATE_LOW, "dq": dq, "dist": DIST}, ensure_ascii=False).replace("<", "\\u003c")
    now = datetime.now(TW).strftime("%Y/%m/%d %H:%M")
    hn = H["全國"]
    _pn = _pipe("render")
    alert = globals().get("PIPE_LAMP", "") + alert                     # 營建股買點燈放最上面
    pipe_card = f"<a class='cd pipe' href=pipeline.html><b>🏗 即將完工建案資料庫</b><small>{_pn}</small><i>打開 →</i></a>" if _pn else ""
    page = f"""<!doctype html><html lang=zh-Hant><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>台灣房市儀表板</title><style>
body{{font-family:-apple-system,'Noto Sans TC','PingFang TC',sans-serif;margin:0;padding:12px;background:#f6f7fb;color:#222}}
.cd{{box-sizing:border-box;max-width:960px;margin:0 auto 12px;background:#fff;border:1.5px solid #c9b8ec;border-radius:14px;padding:10px 14px}}
h2{{font-size:18px;margin:4px 0 8px}}h3{{font-size:15px;margin:2px 0 8px}}a{{color:#5a32a3}}
table{{border-collapse:collapse;width:100%;font-size:13px}}td,th{{padding:5px 7px;border-bottom:1px solid #eee;text-align:right;white-space:nowrap}}
td:first-child,th:first-child{{text-align:left}}th{{background:#f3eefb;position:sticky;top:0}}
.st th{{cursor:pointer;user-select:none}}.st th:after{{content:' ⇅';color:#bbb;font-size:11px}}.st th.a:after{{content:' ▲';color:#5a32a3}}.st th.d:after{{content:' ▼';color:#5a32a3}}
.up{{color:#c0392b}}.dn{{color:#1e8449}}.w{{overflow-x:auto}}
.k{{display:flex;flex-wrap:wrap;gap:8px}}.k>div{{flex:1 1 140px;border:1px solid #e3dcf3;border-radius:10px;padding:6px 10px;background:#fcfaff}}
.k b{{font-size:19px;color:#5a32a3;display:block}}.k small{{color:#777}}
.nt{{font-size:12px;color:#6b4e00;background:#fff8e1;border:1px solid #f0d48a;border-radius:8px;padding:6px 10px;margin-top:8px;line-height:1.6}}
.chips{{display:flex;flex-wrap:wrap;gap:6px;margin:4px 0 6px}}.chips span{{font-size:12px;padding:3px 9px;border-radius:12px;border:1.5px solid;cursor:pointer;user-select:none}}
.chips span.off{{opacity:.35}}.rd{{font-size:12.5px;color:#444;min-height:38px;line-height:1.5;margin:2px 0}}svg{{display:block;width:100%;height:auto;touch-action:pan-y}}
.hint{{font-size:12px;color:#5a32a3;margin:-4px 0 6px}}#ct td:first-child{{color:#5a32a3;cursor:pointer;text-decoration:underline dotted}}#ct tr.sel td{{background:#f3eefb}}
#dt td:first-child,#dt th:first-child,#ct td:first-child,#ct th:first-child{{position:sticky;left:0;z-index:1}}#dt td:first-child{{background:#fcfaff;font-weight:600}}#ct td:first-child{{background:#fff}}#dt th:first-child,#ct th:first-child{{z-index:2}}#dp{{margin-top:8px}}#dp .box{{border:1.5px solid #c9b8ec;border-radius:10px;padding:8px 10px;background:#fcfaff}}#dp h4{{margin:0 0 6px;font-size:14px}}#dp .x{{float:right;cursor:pointer;color:#888}}
.md{{display:inline-flex;flex-wrap:wrap;gap:6px;margin:0 0 6px}}.md span{{font-size:12.5px;padding:4px 10px;border-radius:8px;border:1.5px solid #5a32a3;color:#5a32a3;cursor:pointer;user-select:none}}.md span.on{{background:#5a32a3;color:#fff}}
.lg{{display:flex;flex-wrap:wrap;gap:14px;font-size:12px;color:#555;margin-top:4px}}.lg i{{display:inline-block;width:16px;height:11px;margin-right:5px;vertical-align:-1px}}.lg i.ln{{height:0;border-top:2.5px dashed #1565c0;vertical-align:4px}}
.al,.alo{{max-width:960px;margin:0 auto 12px;border-radius:14px;box-sizing:border-box}}.al{{background:#fff5f5;border:2.5px solid #e60000;padding:0 0 10px;overflow:hidden}}
.alh{{background:#e60000;color:#fff;font-size:18px;font-weight:800;padding:9px 14px;display:flex;align-items:center;gap:9px}}.alh .dot{{flex:none;width:14px;height:14px;border-radius:50%;background:#fff;animation:bl 1.2s infinite}}
@keyframes bl{{50%{{opacity:.25}}}}@media(prefers-reduced-motion:reduce){{.alh .dot{{animation:none}}}}
.als{{font-size:13px;padding:8px 14px 0;color:#8a1010}}.al ol{{margin:8px 14px 0;padding-left:22px;font-size:14px;line-height:1.65}}.al li{{margin-bottom:3px}}.al details.sub{{margin:8px 14px 0}}
[data-go]{{cursor:pointer}}[data-go]:active{{opacity:.7}}[data-go]::after{{content:"看圖表 ↓";display:block;text-align:right;color:#5a32a3;font-weight:700;font-size:12.5px;margin-top:3px}}.al[data-go]::after{{padding:0 14px}}.fl{{animation:fl 1.6s}}@keyframes fl{{0%,60%{{box-shadow:0 0 0 4px #b79df0}}100%{{box-shadow:none}}}}.alo{{background:#eef0f3;color:#555;font-size:12.5px;padding:7px 12px;line-height:1.5}}.alo .dot{{display:inline-block;width:10px;height:10px;border-radius:50%;background:#aab0b8;margin-right:7px}}
.rb>summary{{cursor:pointer;list-style:none;position:relative;padding-right:52px;font-size:15px}}.rb>summary::-webkit-details-marker{{display:none}}.rb>summary small{{display:block;font-size:12.5px;color:#666;margin-top:3px}}.rb>summary:after{{content:'展開 ▼';position:absolute;right:0;top:2px;font-size:12.5px;color:#5a32a3}}.rb[open]>summary:after{{content:'收起 ▲'}}
.bh{{font-size:13.5px;font-weight:700;margin:10px 0 4px;color:#5a32a3}}.bt th{{vertical-align:bottom;line-height:1.35}}.bt td:first-child,.bt th:first-child{{position:sticky;left:0;background:#fff;z-index:1}}.bt th:first-child{{background:#f3eefb}}@media(max-width:600px){{.bt td,.bt th{{padding:5px 4px;font-size:12px}}}}.bt tr.ho td{{background:#fff4e5;font-weight:700}}.rorg{{color:#d06a00}}.rgrn{{color:#1e8449}}.bt tr.hg td{{background:#eaf6ee;font-weight:700}}.sl>div{{margin:7px 0;line-height:2}}.sl>div>b{{display:block;font-size:13px;line-height:1.5}}.sc{{display:inline-block;font-size:12.5px;line-height:1.5;border-radius:8px;padding:2px 8px;margin:0 6px 5px 0;border:1px solid}}.sc i{{font-style:normal;font-size:11px;opacity:.8;margin-left:4px}}.sc.g{{background:#eaf6ee;border-color:#8fcaa3;color:#176b39}}.sc.o{{background:#fff4e5;border-color:#f3c48b;color:#8a4a00}}.sc.r{{background:#fdeeee;border-color:#eeb4b4;color:#a61b1b}}.sc.n{{background:#f4f5f7;border-color:#dcdfe5;color:#555}}.sc small{{font-size:11px}}#stt td{{vertical-align:middle}}#stt td .sc{{margin:0}}#dt td .sc{{margin:0}}#dt td small{{color:#666;font-size:11.5px}}.cb small{{font-size:11.5px;opacity:.75}}#mbox{{border:1.5px solid #c9b8ec;border-radius:10px;padding:8px 10px;margin:4px 0 12px;background:#fcfaff}}#mbox h3{{margin:0 0 4px}}#mx{{float:right;font:inherit;font-size:13px;border:0;background:none;color:#5a32a3;padding:4px 0 4px 10px;cursor:pointer}}
.tip{{font-size:13.5px;min-height:24px;line-height:24px;margin:4px 0;color:#444;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}.pie [data-i]{{transition:opacity .12s;cursor:pointer}}.pie.h [data-i]{{opacity:.28}}.pie.h [data-i].s{{opacity:1}}.hb{{fill:transparent}}.hb.s{{fill:rgba(230,126,34,.16)}}.tt.s{{color:#c05e00;font-weight:700}}.tt{{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}.pst{{border-radius:10px;padding:7px 11px;font-size:13px;line-height:1.6;margin:0 0 6px;border:1.5px solid}}.pst.r{{background:#fdecec;border-color:#e08a8a}}.pst.o{{background:#fff4e5;border-color:#ef9b3a}}.pst.g{{background:#e8f6ec;border-color:#57b277}}.pst.n{{background:#f3f3f7;border-color:#d5d5de}}.alo.half{{background:#fff4e5;color:#6b4300;border:1.5px solid #ef9b3a}}.alo.half .dot{{background:#ef7d00}}.alo.half .stg .on{{background:#ef7d00;border-color:#ef7d00;color:#fff}}.al.alb{{background:#eef5ff;border-color:#1565c0}}.al.alb .alh{{background:#1565c0}}.al.alb .stg .on{{background:#1565c0;border-color:#1565c0;color:#fff}}.tg{{display:grid;grid-template-columns:repeat(auto-fill,minmax(155px,1fr));gap:8px;margin-top:8px}}.tg>div{{border:1px solid #e3dcf3;border-radius:10px;padding:7px 8px;background:#fcfaff}}.tg b{{display:block;font-size:13px;line-height:1.35}}.tg small{{color:#666;font-size:11.5px}}
.sc.ctg{{font-size:11px;padding:1px 6px;margin:3px 4px 0 0;border-radius:6px;line-height:1.5;font-weight:700;display:inline-block}}td.pn{{color:#5a32a3;cursor:pointer;font-weight:600}}td.pn u{{text-underline-offset:3px}}td.pn>u{{display:block}}.tg1{{display:inline-block;white-space:nowrap;margin-right:4px;font-size:11.5px;font-weight:700;border-radius:6px;padding:1px 7px;margin-top:3px;line-height:1.55}}.tg1.m{{background:#e3f0ff;color:#0d4f9e;border:1px solid #9cc4f2}}.tg1.v{{background:#fdeef6;color:#9b1c62;border:1px solid #eeb0d2}}.near1 .v{{background:#fdeef6;color:#9b1c62;border:2px solid #e08bb9}}.near1 .v span{{display:block;color:#5c1540;font-size:13.5px;margin-top:3px}}.near1 .v span b{{display:inline!important;font-size:15px!important;margin-right:6px}}.md span[hidden]{{display:none}}.tg1.c{{background:#fff1dc;color:#9a4b00;border:1px dashed #ef9a3d}}.tg1[data-u]{{cursor:pointer}}.tg1.on{{outline:2px solid #5a32a3;outline-offset:1px}}.near1 .c{{background:#fff1dc;color:#9a4b00;border:2px dashed #ef9a3d}}#tgp{{position:fixed;z-index:99999;max-width:min(280px,92vw);background:#fff;color:#222;border:1.5px solid #5a32a3;border-radius:10px;box-shadow:0 6px 22px rgba(0,0,0,.28);padding:8px 12px;font-size:13px;line-height:1.55}}#tgp[hidden]{{display:none}}#tgp div+div{{border-top:1px solid #eee;margin-top:6px;padding-top:6px}}#tgp b,#tgp span{{display:block}}#tgp span{{color:#555}}#tgp i{{display:block;font-style:normal;font-size:12px;color:#9a4b00;margin-top:4px}}.tg1.p{{background:#e8f6ec;color:#176b39;border:1px solid #a9d9b8}}.near1{{display:flex;flex-wrap:wrap;gap:8px;margin:8px 0}}.near1 div{{flex:1 1 150px;border-radius:10px;padding:8px 12px;font-size:13px;line-height:1.45}}.near1 b{{display:block;font-size:19px}}.near1 .m{{background:#e3f0ff;color:#0d4f9e;border:2px solid #4d94e0}}.near1 .p{{background:#e8f6ec;color:#176b39;border:2px solid #57b277}}#pbk{{font:inherit;font-size:13px;border:1px solid #cdbdeb;background:#fff;color:#5a32a3;border-radius:8px;padding:5px 10px;cursor:pointer}}.sm{{display:grid;grid-template-columns:repeat(auto-fit,minmax(104px,1fr));gap:6px;margin:6px 0 8px}}.sm div{{border:1px solid #e3dcf3;border-radius:9px;padding:5px 8px;background:#fcfaff}}.sm small{{display:block;color:#777;font-size:11.5px}}.sm b{{font-size:13.5px}}.sm2{{background:#f0f9f2;border:1px solid #b9dfc4;border-radius:9px;padding:7px 10px;font-size:13.5px;line-height:1.6;margin:6px 0}}.nw{{display:flex;flex-wrap:wrap;gap:12px;align-items:flex-start}}.rdw{{flex:1 1 250px;max-width:340px;margin:0 auto}}.rdw:empty{{display:none}}.rt{{min-height:20px;text-align:center;font-size:13px;color:#c05e00;font-weight:700}}.rp{{cursor:pointer}}.rp.s circle{{fill:#ffe2bd;stroke:#ef7d00;stroke-width:2.5}}.nl{{flex:2 1 290px}}.nl h4{{margin:9px 0 2px;font-size:13.5px;color:#5a32a3}}.nl>div{{display:flex;gap:7px;align-items:baseline;padding:5px 3px;border-bottom:1px solid #f0eef6;font-size:13.5px}}.nl>div.s{{background:#fff4e5}}.nl i{{font-style:normal}}.nl span{{flex:1}}.nl small{{color:#777;font-size:11.5px}}.nl b{{white-space:nowrap}}.nl b.n5{{color:#1e8449}}.nl>div>small{{min-width:70px;text-align:right}}.gm{{margin:10px 0 6px;border:1px solid #e3dcf3;border-radius:10px;overflow:hidden;background:#eee}}.gm iframe{{display:block;width:100%;height:300px;border:0}}.gb{{display:block;text-align:center;background:#5a32a3;color:#fff!important;text-decoration:none;border-radius:10px;padding:10px;font-weight:700;font-size:14px}}td.pc{{color:#5a32a3;text-decoration:underline;text-underline-offset:3px;cursor:pointer;font-weight:700}}#pm{{position:fixed;inset:0;background:rgba(20,15,35,.5);z-index:50;display:flex;align-items:center;justify-content:center;padding:12px}}#pm[hidden]{{display:none}}.pmb{{-webkit-overflow-scrolling:touch;touch-action:pan-x pan-y pinch-zoom}}.pmb svg{{touch-action:pan-x pan-y pinch-zoom}}.pmb{{background:#fff;border-radius:14px;padding:12px;width:100%;max-width:820px;max-height:88vh;overflow:auto;position:relative;box-sizing:border-box;overscroll-behavior:contain}}#pmx{{position:sticky;top:0;float:right;z-index:3;font:inherit;font-size:16px;width:36px;height:36px;border:0;border-radius:50%;background:#f0ebfb;color:#5a32a3;cursor:pointer}}#pmc h3{{margin:4px 0 8px}}#pjt td:first-child,#pjt td:nth-child(2){{white-space:normal;text-align:left;min-width:84px}}#pjt th:nth-child(2){{text-align:left}}.pl .gx{{cursor:pointer}}.pl em{{font-style:normal;font-size:11.5px;color:#5a32a3;background:#f1ecfb;border-radius:9px;padding:1px 7px;white-space:nowrap}}.pl .gx.op em{{background:#5a32a3;color:#fff}}.pl .gm2{{display:flex;flex-wrap:wrap;gap:4px 6px;padding:6px 4px 8px 20px;background:#faf8ff}}.pl .gm2[hidden]{{display:none}}.pl .gm2 span{{background:#fff;border:1px solid #ddd3f2;border-radius:8px;padding:2px 8px;font-size:12.5px;flex:none}}.pl .gm2 small{{color:#888}}@media(max-width:480px){{#cobt th,#cobt td{{padding-left:5px;padding-right:5px}}}}.qb{{position:relative;margin:4px 0 8px}}#q{{width:100%;box-sizing:border-box;font:inherit;font-size:16px;padding:10px 40px 10px 12px;border:1.5px solid #b9a6e3;border-radius:10px;background:#fff;color:#222;-webkit-appearance:none}}#q::-webkit-search-cancel-button{{display:none}}#q:focus{{outline:2px solid #5a32a3;outline-offset:0}}#qx{{position:absolute;right:6px;top:50%;transform:translateY(-50%);border:0;background:#efe9fb;color:#5a32a3;border-radius:50%;width:28px;height:28px;font-size:14px;cursor:pointer}}#qx[hidden]{{display:none}}#qr{{border:1px solid #ddd3f2;border-radius:10px;background:#faf8ff;padding:6px 8px;margin:0 0 10px;max-height:min(420px,60vh);overflow:auto;overscroll-behavior:contain}}#qr[hidden]{{display:none}}.qs>b{{display:block;font-size:12.5px;color:#5a32a3;margin:6px 2px 2px}}.qs button{{display:flex;flex-wrap:wrap;gap:0 8px;align-items:baseline;width:100%;text-align:left;font:inherit;font-size:14.5px;border:0;border-bottom:1px solid #ece6f8;background:none;color:#222;padding:8px 4px;cursor:pointer}}.qs button:hover,.qs button:focus{{background:#efe9fb}}.qs small{{color:#777;font-size:12.5px}}.qs u{{color:#5a32a3}}@media(max-width:480px){{#ct .ctg{{display:block;width:max-content}}#ct th:nth-child(2){{white-space:normal}}#ct th,#ct td{{padding-left:3px;padding-right:3px}}#ct .ctg{{padding:1px 4px;margin-right:0}}}}.pl .gm2 .col{{cursor:pointer;border-color:#b9a6e3}}.pl .gm2 .col small{{color:#5a32a3}}.pl u.col{{cursor:pointer;color:#5a32a3;text-underline-offset:3px;padding:6px 0}}.gn{{color:#7a5cc0!important;font-weight:400}}.pie{{display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin:6px 0 10px}}.pie svg{{width:210px;flex:0 0 210px;margin:0 auto}}.pie .pl{{flex:1 1 260px;font-size:13px}}.pl div{{display:flex;gap:7px;align-items:baseline;padding:3px 0;border-bottom:1px solid #f0eef6}}.pl i{{flex:0 0 11px;height:11px;border-radius:3px}}.pl span{{flex:1}}.pl b{{min-width:46px;text-align:right}}.pl small{{color:#777;min-width:92px;text-align:right}}#stt td small{{color:#666;font-size:11.5px}}#stt tr.star td{{background:#f0f9f2}}#stt td:first-child{{font-weight:600;color:#5a32a3;cursor:pointer}}.cb{{font:inherit;font-size:13px;line-height:1.5;border:1px solid #cdbdeb;background:#fff;color:#5a32a3;border-radius:8px;padding:4px 10px;margin:0 6px 5px 0;cursor:pointer}}.cb.on{{background:#5a32a3;color:#fff;border-color:#5a32a3}}.ar{{font-size:11px;color:#888;margin:0 6px 0 2px}}.no{{font-size:12.5px;color:#999}}#ct td[data-tag]::after{{content:attr(data-tag);display:inline-block;margin-left:5px;font-size:10.5px;font-weight:700;border-radius:6px;padding:0 5px}}#ct td[data-tk=g]::after{{background:#1e8449;color:#fff}}#ct td[data-tk=o]::after{{background:#ffe3c2;color:#8a4a00}}.alg{{border-color:#ef7d00;background:#fffaf3}}.alg .alh{{background:#ef7d00}}.alg .als{{color:#8a4a00}}.stg{{display:flex;flex-wrap:wrap;gap:6px;margin:7px 0 0}}.al .stg{{margin:9px 14px 0}}.stg span{{font-size:12px;padding:3px 9px;border-radius:999px;border:1px solid #c9ced6;color:#8a909a;background:#fff}}.stg .on{{font-weight:700;color:#fff;border-color:transparent}}.stg .s1{{background:#6b7280}}.stg .s2{{background:#ef7d00}}.stg .s3{{background:#e60000}}
.bt tr.hl td{{background:#fff0f0;font-weight:700}}
td{{-webkit-tap-highlight-color:transparent}}tr.pk>td{{background:#fff3c4!important}}@media(hover:hover){{table tr:not(.pk):hover>td{{background:#faf6e6}}}}
.rlow{{display:inline-block;background:#e60000;color:#fff;font-weight:700;font-size:12.5px;border-radius:8px;padding:2px 8px;margin:2px 0}}.k>div.lowk{{border:2px solid #e60000}}.k div>small{{display:block}}
.lsb{{padding:8px 14px 0;font-size:14px}}.lsw{{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}}.lsn{{font-size:12px;color:#777;line-height:1.5}}.lsw .lsk{{display:block;border:1.5px solid #e60000;background:#fff;color:#c00000;border-radius:9px;padding:4px 10px;font-size:15.5px;font-weight:800;text-decoration:none;white-space:nowrap;line-height:1.35}}.lsw .lsk small{{display:block;font-size:11.5px;font-weight:500;color:#666;margin:0}}.half .lsk{{border-color:#ef7d00;color:#a85b00}}a.pipe{{display:block;color:inherit;text-decoration:none;border:1.5px solid #5a32a3;position:relative;padding-right:76px}}a.pipe small{{display:block;color:#666;font-size:12.5px;margin-top:2px}}a.pipe i{{position:absolute;right:14px;top:50%;transform:translateY(-50%);font-style:normal;color:#5a32a3;font-weight:700;font-size:13px}}details.sub{{margin-top:8px}}details.sub summary{{cursor:pointer;font-size:13px;color:#5a32a3}}
</style></head><body>{NAV_HTML}
{alert}
<div class=cd><h2>🏠 台灣房市儀表板 <small style="color:#888;font-weight:400;font-size:12px">更新 {now}</small></h2>
<div class=k>
<div><small>全國建物買賣移轉 {lm.replace('-', '/')}</small><b>{ln:,} 棟</b><small>月增 {_f(_pct(ln, vd.get(pm)))}・年增 {_f(_pct(ln, vd.get(py)))}</small></div>
<div><small>{y} 年 1~{m} 月累計</small><b>{ytd / 1e4:.2f} 萬棟</b><small>年增 {_f(_pct(ytd, ytdp))}</small></div>
<div><small>近 12 個月合計</small><b>{s12 / 1e4:.1f} 萬棟</b><small>前一年同期 {s12p / 1e4:.1f} 萬棟({_f(_pct(s12, s12p))})</small></div>
<div><small>住宅價格指數(全國 {Q[-1]})</small><b>{hn[-1]:.1f}</b><small>年增 {_f(_pct(hn[-1], hn[-5]))}・距高點 {_f(_pct(hn[-1], max(hn)))}</small></div>
<div{' class=lowk' if low else ''}><small>五大銀行新承做房貸利率 {rate[-1][0].replace('-', '/')}</small><b>{rate[-1][1]:.3f}%</b>{r_tag}</div>
</div></div>
{pipe_card}
<div class=cd id=rtc><h3>📈 房價走勢 × 房貸利率</h3>
<div class=md id=md><span data-m=o class=on>中古屋單價(2012 年起)</span><span data-m=i>內政部房價指數(2020 年起)</span></div>
<div class=chips id=hc></div><div class=rd id=hr></div><svg id=hs viewBox="0 0 760 340"></svg>
<div class=lg><span><i style="background:#cdeccf"></i>房貸利率比一年前低</span><span><i class=ln></i>房貸利率(右軸)</span><span><b style='color:#1e8449'>● 回穩</b>　<b style='color:#ef7d00'>● 待觀察</b>　<b style='color:#d32f2f'>● 在跌</b>　<b style='color:#1565c0'>◆ 低點訊號</b>(看中古屋單價)</span></div>
<div class=nt id=hn></div>
<h3 style="margin-top:12px">內政部住宅價格指數 {Q[-1]}</h3>
<div class=w><table class=st id=ht>{_th(["地區", "最新指數", "季增", "年增", "距高點", "高點", "2020Q1 以來"])}{hp_tbl}</table></div>
<div class=nt>住宅價格指數是內政部用實價登錄算的「同品質房子」價格變化,看的是中古屋與新成屋,不含預售。按表頭可以排序。</div></div>

{bt_card}<div class=cd id=vsc><h3>📊 成交量:全國每月建物買賣移轉棟數(柱)與近 12 個月合計(線)</h3>
<div class=md id=vpb><span role=button tabindex=0>疊加房價</span></div>
<div class=rd id=vr>手指/滑鼠移到圖上看數字</div><svg id=vs viewBox="0 0 760 280"></svg>
<div class=lg><span><b style="color:#d32f2f">▼ 量縮</b>　<b style="color:#ef7d00">◆ 止跌(觀察)</b>　<b style="color:#1e8449">▲ 回升</b></span><span>近 6 個月和一年前比,差 5% 以上才算</span><span id=vpl style="color:#00838f;font-weight:700"><i class=ln style="border-top-color:#00838f"></i>全國房價指數(最右邊刻度)</span></div>
<div class=nt>近 12 個月合計可以去掉季節性(2 月過年、12 月趕交屋)。2024 年 9 月起第七波信用管制,12 個月合計從約 35 萬棟掉到 26 萬棟上下。<br>房價指數:2020 年起是內政部住宅價格指數(每季,公布比成交量晚);2019 年以前是信義房價指數(每年一點),換算後接在一起,看長期方向就好。</div></div>

{st_card}
<div class=cd id=cnc><h3>🗺 {cn_title}</h3>
<div class=qb><input id=q type=search autocomplete=off enterkeyhint=search placeholder="🔍 搜尋建案、建商、捷運" aria-label=搜尋><button type=button id=qx hidden aria-label=清除>✕</button></div><div id=qr hidden></div><div class=hint>👉 搜尋可用空白分開多個字,例如「北屯 寶佳」。縣市下面的小標籤是價格和房仲的狀態。點縣市名稱看各鄉鎮市區;往右滑,點預售筆數那欄<b>畫底線的數字</b>,看建案、建商和價格</div><div class=w><table class=st id=ct>{cn_tbl}</table></div>
<div id=dp></div>{cn_note}</div>

<div class=cd id=psc><h3>🏗 預售屋走勢:全國和六都</h3>
<div class=md id=pmd><span data-m=p>預售單價(萬/坪)</span><span data-m=n>預售成交筆數</span></div><div class=chips id=pch></div>
<div class=nt id=psw hidden style="background:#fff4e5;border-color:#ef7d00"></div><div class=rd id=psr></div><svg id=pss viewBox="0 0 760 320"></svg>
<div class=nt>單價是實價登錄預售屋的單價中位數,含車位攤算,每季。各季成交的地段和建案不同,價格會跳,看趨勢就好。全國價格會受「哪個縣市賣得多」影響。<b>灰底:</b>2021 年 7 月以前預售屋沒有全面即時登錄,筆數偏少,不能和後面直接比。一季不到 30 筆的不畫單價。已解約的不算。</div></div>

{_cxl_html()}

<div class=cd id=tpc><h3>🏆 六都推案最多的前三區</h3><div id=tpn class=hint></div>
<div class=w><table class=bt id=tpt></table></div>
<div class=chips id=tpch style="margin-top:12px"></div><div class=md id=tpm><span data-m=5>推案戶數</span><span data-m=6>預售成交</span><span data-m=7>預售單價</span></div>
<div class=rd id=tpr></div><svg id=tps viewBox="0 0 760 300"></svg>
<div class=nt>推案戶數 = 建商向政府申報備查的建案總戶數,以備查日期計算,不等於已開賣或已賣出。</div></div>

<div class=cd id=bdc><h3>🥧 建商推案佔比</h3><div class=chips id=bdch></div><div class=md id=bdm><span data-y=0>近一年</span><span data-y=1>2021 年 7 月至今</span></div><div class=md id=bdg><span data-g=1 class=on>依集團合併</span><span data-g=0>依公司</span></div><div class=hint>👉 點「戶・案」或公司名稱,看有哪些建案和位置</div><div id=bdp></div>
<div class=nt>依備查戶數計算。建商名稱是建照上的「起造人」;由銀行或建經公司信託的案子,會顯示受託單位,不一定是真正的建商。<br><b>集團合併</b>:目前整理了寶佳、興富發、富宇、麗寶四個,只收至少兩份公開資料都列入的公司,是<b>市場整理,不是官方名單</b>,可能有漏。皇普、大華、佳茂各家說法不同,沒有合併。其他建商還是一家一家算。</div></div>
<details class="cd rb" id=t10><summary><b>🏢 前 10 大建商:歷年推案量走勢</b><small id=t10s></small></summary><div id=t10g class=tg></div>
<div class=nt>依 2021 年 7 月至今的備查總戶數排名,十張圖用同一個刻度,可以直接比高低。2021 年只有下半年,<b>最後一年還沒過完</b>,都不能直接跟整年比。銀行、信託、建經公司是受託單位,不列入排名;同一集團用不同公司推案會分開算。</div></details>
<div id=pm hidden><div class=pmb role=dialog aria-modal=true><button type=button id=pmx aria-label=關閉>✕</button><div id=pmc></div></div></div>

<div class=cd id=npc><h3>💰 新推案價格:國泰房地產指數 {ca['期間']}</h3><div class=w><table class=st>{ca_tbl}</table></div>
<div class=nt>國泰指數看的是新推案「可能成交價」,跟上面內政部指數口徑不同,不能直接比。</div></div>

<div class=cd id=npq><h3>🏗 預售屋推案量 {ca['期間']}</h3><div class=k>
<div><small>國泰:新推個案</small><b>{ca['推案件數']} 件</b><small>{ca['推案戶數']:,} 戶,季增 {ca['戶數季增']}%</small></div>
<div><small>國泰:總推案金額</small><b>{ca['推案金額億']:,} 億</b><small>季增 {ca['金額季增']}%;30 天銷售率 {ca['銷售率30天']}%</small></div>
<div><small>591:六都+新竹新案總銷</small><b>{p5['六都新竹總銷億']:,} 億</b><small>季增 {p5['季增']}%・年增 {p5['年增']}%;前三季全國 {p5['前三季全國兆']} 兆,7 年新低</small></div></div></div>

{bk_card}


<div class=cd style="font-size:12px;color:#666;line-height:1.7">資料來源:內政部建物所有權登記(買賣)、內政部住宅價格指數、中央銀行五大銀行新承做放款利率(經好房價整理的公開資料);
六都地政局、國泰房地產指數、591 新建案、內政部不動產服務業資訊系統(媒體報導)。以上是歷史統計,不是投資建議。</div>

<script>
const BAD=[];function run(f){{try{{f()}}catch(e){{console.error(e);BAD.push(String(e&&e.message||e));let b=document.getElementById("bad");if(!b){{b=document.createElement("div");b.id="bad";b.style.cssText="max-width:960px;margin:0 auto 12px;box-sizing:border-box;background:#fdecec;border:2px solid #d32f2f;border-radius:12px;padding:10px 14px;font-size:13.5px;line-height:1.6";document.body.prepend(b)}}b.textContent="⚠️ 有 "+BAD.length+" 個區塊載入失敗,其他部分可以正常使用。請到 GitHub 重新執行一次 House dashboard;還是這樣的話,把這行拍給 Claude:"+BAD.join(" / ").slice(0,300)}}}}
const D={js};
const COL={{"全國":"#222","臺北市":"#c0392b","新北市":"#e67e22","桃園市":"#16a085","臺中市":"#2e86c1","臺南市":"#8e44ad","高雄市":"#b7950b"}};
const on=new Set(["全國","臺北市","臺中市","高雄市"]);
const NS="http://www.w3.org/2000/svg";const WW=innerWidth<600?440:760;
function el(t,a,p){{const e=document.createElementNS(NS,t);for(const k in a)e.setAttribute(k,a[k]);if(p)p.appendChild(e);return e}}
function axis(svg,W,H,L,R,T,B,lo,hi,fmt,n){{svg.setAttribute("viewBox","0 0 "+W+" "+H);for(let i=0;i<=n;i++){{const v=lo+(hi-lo)*i/n,y=T+(hi-v)/(hi-lo)*(H-T-B);
 el("line",{{x1:L,x2:W-R,y1:y,y2:y,stroke:"#eee"}},svg);const t=el("text",{{x:L-5,y:y+3,"font-size":10,fill:"#999","text-anchor":"end"}},svg);t.textContent=fmt(v)}}}}
function hover(svg,W,L,R,n,cb,rd){{const ln=el("line",{{y1:0,y2:9999,stroke:"#999","stroke-dasharray":"3 3",visibility:"hidden","pointer-events":"none"}},svg);
 function mv(ev){{const r=svg.getBoundingClientRect(),cx=(ev.touches?ev.touches[0].clientX:ev.clientX);const x=(cx-r.left)/r.width*W;
  let i=Math.round((x-L)/(W-L-R)*(n-1));i=Math.max(0,Math.min(n-1,i));const xx=L+i*(W-L-R)/(n-1);ln.setAttribute("x1",xx);ln.setAttribute("x2",xx);ln.setAttribute("visibility","visible");rd.innerHTML=cb(i)}}
 const base=rd.innerHTML,lock=()=>{{const w=rd.clientWidth;if(!w)return;const g=rd.cloneNode(false);g.removeAttribute("id");g.style.cssText="position:absolute;visibility:hidden;min-height:0;width:"+w+"px";rd.parentNode.appendChild(g);let h=0;for(let i=0;i<n;i+=Math.max(1,Math.floor(n/300))){{g.innerHTML=cb(i);h=Math.max(h,g.offsetHeight)}}g.innerHTML=base;h=Math.max(h,g.offsetHeight);g.remove();rd.style.minHeight=h+"px"}};lock();
 let lt=0;svg.addEventListener("touchend",()=>lt=Date.now(),{{passive:true}});svg.addEventListener("mouseleave",()=>{{if(Date.now()-lt<800)return;ln.setAttribute("visibility","hidden");rd.innerHTML=base}});
 svg.addEventListener("mousemove",mv);svg.addEventListener("touchmove",mv,{{passive:true}});svg.addEventListener("touchstart",mv,{{passive:true}})}}
const MK={{L:["#b8560a","落底"],g:["#1e8449","回穩"],o:["#ef7d00","待觀察"],r:["#d32f2f","在跌"]}};
const VK={{r:["#d32f2f","量縮"],o:["#ef7d00","量止跌"],g:["#1e8449","量回升"]}};
function vmk(g,x,y,z){{const p={{r:"M-6.5 -5h13l-6.5 11z",g:"M-6.5 5h13l-6.5 -11z",o:"M0 -7l7 7l-7 7l-7 -7z"}}[z];el("path",{{d:p,transform:"translate("+x+","+y+")",fill:VK[z][0],stroke:"#fff","stroke-width":1.5}},g)}}
const vmT=z=>z?" <b style='color:"+VK[z][0]+"'>"+{{r:"▼",o:"◆",g:"▲"}}[z]+VK[z][1]+(z=="o"?"(觀察)":"")+"</b>":"";
function dia(g,x,y){{el("path",{{d:"M"+x+" "+(y-7.5)+"l7.5 7.5l-7.5 7.5l-7.5 -7.5z",fill:"#1565c0",stroke:"#fff","stroke-width":1.6}},g)}}
const loT=(a,i)=>(a||[]).includes(i)?" <b style='color:#1565c0'>◆低點訊號</b>":"";
function mkT(a,i){{return (a||[]).filter(m=>m[0]==i).map(m=>" <b style='color:"+MK[m[1]][0]+"'>●"+MK[m[1]][1]+"</b>").join("")}}
function mkL(g,x,y,z,W,ob,tt){{const hw=tt?tt.length*6:z=="o"?19:14;let best=null;[[0,-9],[0,20],[-hw-8,4],[hw+8,4],[0,-22],[0,33],[-hw-8,-12],[-hw-8,20],[0,-36],[0,47],[-hw-22,-26],[-hw-22,34]].forEach(([a,b],k)=>{{const cx=Math.min(Math.max(x+a,hw+40),W-hw-2),cy=y+b,s=ob.filter(o=>Math.abs(o[0]-cx)<hw+3&&o[1]>cy-13&&o[1]<cy+5).length*3+k*.9+(cy<14||cy>g.viewBox.baseVal.height-24?50:0);if(!best||s<best[0])best=[s,cx,cy]}});
 for(let q=-hw;q<=hw;q+=6)ob.push([best[1]+q,best[2]-4],[best[1]+q,best[2]-4],[best[1]+q,best[2]-4]);const e=el("text",{{x:best[1],y:best[2],"font-size":11.5,"font-weight":700,fill:(MK[z]||["#1565c0"])[0],"text-anchor":"middle",stroke:"#fff","stroke-width":2.5,"paint-order":"stroke","pointer-events":"none"}},g);if(z=="b")e.setAttribute("fill","#1565c0");e.textContent=tt||MK[z][1]}}
function obs(A){{const o=[];A.forEach(p=>{{for(let i=1;i<p.length;i++){{const a=p[i-1],b=p[i];if(!a||!b)continue;for(let k=0;k<4;k++)o.push([a[0]+(b[0]-a[0])*k/4,a[1]+(b[1]-a[1])*k/4])}}if(p.length&&p[p.length-1])o.push(p[p.length-1])}});return o}}
let MODE=D.oq.length?"o":"i";
const NOTE={{o:"實價登錄屋齡 3 年以上中古屋的單價中位數(萬/坪,含車位攤算),每季。會受當季成交物件影響,短期跳動看趨勢就好。",i:"內政部住宅價格指數,同品質房子的價格變化,每季。"}};
function drawH(){{const svg=document.getElementById("hs"),rd=document.getElementById("hr");const nw=svg.cloneNode(false);svg.replaceWith(nw);const g=nw;
 const q=MODE=="o"?D.oq:D.q,P=MODE=="o"?D.oh:D.h,cs=Object.keys(P).filter(c=>on.has(c)),W=WW,H=WW<600?320:340,L=36,R=38,T=16,B=24,n=q.length;
 document.getElementById("hn").textContent=NOTE[MODE]+" 綠底 = 該季房貸平均利率比一年前同季低 0.05 個百分點以上。";
 let lo=1e9,hi=-1e9;cs.forEach(c=>P[c].forEach(v=>{{if(v!=null){{lo=Math.min(lo,v);hi=Math.max(hi,v)}}}}));if(!cs.length){{lo=0;hi=100}}
 lo=Math.floor(lo/10)*10;hi=Math.ceil(hi/10)*10;let nt=(hi-lo)/10;if(nt>8){{lo=Math.floor(lo/20)*20;hi=Math.ceil(hi/20)*20;nt=(hi-lo)/20}}
 const X=i=>L+i*(W-L-R)/(n-1),Y=v=>T+(hi-v)/(hi-lo)*(H-T-B),hw=(W-L-R)/(n-1)/2;
 q.forEach((k,i)=>{{const r=D.rq[k];if(r&&r[1]!=null&&r[1]<=D.low){{const a=Math.max(L,X(i)-hw),b=Math.min(W-R,X(i)+hw);el("rect",{{x:a,y:T,width:b-a+.3,height:H-T-B,fill:"#cdeccf"}},g)}}}});
 axis(g,W,H,L,R,T,B,lo,hi,v=>v.toFixed(0),nt);
 const rs=q.map(k=>D.rq[k]?D.rq[k][0]:null),ok=rs.filter(v=>v!=null);const rl=Math.floor(Math.min(...ok)*2)/2,rh=Math.ceil(Math.max(...ok)*2)/2,YR=v=>T+(rh-v)/(rh-rl)*(H-T-B);
 for(let v=rl;v<=rh+.01;v+=.5){{const t=el("text",{{x:W-R+4,y:YR(v)+3,"font-size":10,fill:"#1565c0"}},g);t.textContent=v.toFixed(1)+"%"}}
 q.forEach((k,i)=>{{if(k.endsWith("Q1")&&(n<30||WW>=600||(+k.slice(0,4))%2==0)){{const t=el("text",{{x:X(i),y:H-6,"font-size":10,fill:"#888","text-anchor":"middle"}},g);t.textContent=k.slice(0,4)}}}});
 const i9=q.indexOf("2024Q3");if(i9>=0){{el("line",{{x1:X(i9),x2:X(i9),y1:T,y2:H-B,stroke:"#c0392b","stroke-dasharray":"4 3"}},g);
  const t=el("text",{{x:X(i9),y:T-5,"font-size":10,fill:"#c0392b","text-anchor":"middle"}},g);t.textContent="第七波信用管制"}}
 const pts=(a,f)=>a.map((v,i)=>v==null?null:X(i).toFixed(1)+","+f(v).toFixed(1)).filter(x=>x).join(" ");
 cs.forEach(c=>el("polyline",{{points:pts(P[c],Y),fill:"none",stroke:COL[c],"stroke-width":c=="全國"?2.6:1.9}},g));
 if(MODE=="o")cs.forEach(c=>(D.oe[c]||[]).forEach(([i,z])=>{{if(P[c][i]!=null)el("circle",{{cx:X(i),cy:Y(P[c][i]),r:WW<600?4:4.8,fill:MK[z][0],stroke:"#fff","stroke-width":1.4}},g)}}));
 el("polyline",{{points:pts(rs,YR),fill:"none",stroke:"#1565c0","stroke-width":2.2,"stroke-dasharray":"6 3"}},g);
 if(MODE=="o"){{const used=obs([...cs.map(c=>P[c].map((v,i)=>v==null?null:[X(i),Y(v)])),rs.map((v,i)=>v==null?null:[X(i),YR(v)])]);cs.forEach(c=>(D.oe[c]||[]).forEach(m=>{{if(P[c][m[0]]!=null)for(let k=0;k<3;k++)used.push([X(m[0]),Y(P[c][m[0]])])}}));cs.forEach(c=>{{const m=(D.oe[c]||[]).slice(-1)[0];if(m&&n-1-m[0]<6&&P[c][m[0]]!=null)mkL(g,X(m[0]),Y(P[c][m[0]]),m[1],W-6,used)}});cs.forEach(c=>(D.lo[c]||[]).forEach(i=>{{if(P[c][i]!=null)dia(g,X(i),Y(P[c][i]))}}));cs.forEach(c=>{{const i=(D.lo[c]||[]).slice(-1)[0];if(i!=null&&n-1-i<6)mkL(g,X(i),Y(P[c][i]),"b",W-6,used,"低點訊號")}})}}
 const cb=i=>{{const r=D.rq[q[i]];return "<b>"+q[i]+"</b> "+cs.map(c=>"<span style='color:"+COL[c]+"'>"+c+" "+(P[c][i]==null?"—":P[c][i].toFixed(1))+(MODE=="o"?mkT(D.oe[c],i)+loT(D.lo[c],i):"")+"</span>").join("　")+(r?"<br><span style='color:#1565c0'>房貸利率 "+r[0].toFixed(2)+"%"+(r[1]==null?"":",比一年前"+(r[1]<0?"低 ":"高 ")+Math.abs(r[1]).toFixed(2)+" 個百分點")+"</span>"+(r[1]!=null&&r[1]<=D.low?" <b style='color:#1e8449'>● 比一年前低</b>":""):"")}};
 rd.innerHTML=cb(n-1);hover(g,W,L,R,n,cb,rd)}}
function chipsH(){{const hc=document.getElementById("hc");hc.innerHTML="";Object.keys(MODE=="o"?D.oh:D.h).forEach(c=>{{const s=document.createElement("span");s.textContent=c;s.style.borderColor=COL[c];s.style.color=COL[c];const zz=(D.st.m||{{}})[c];if(MODE=="o"&&MK[zz])s.innerHTML=esc(c)+" <b style='color:"+MK[zz][0]+";font-size:11px'>●"+MK[zz][1]+"</b>";
 if(!on.has(c))s.className="off";s.onclick=()=>{{on.has(c)?on.delete(c):on.add(c);s.className=on.has(c)?"":"off";drawH()}};hc.appendChild(s)}})}}
document.querySelectorAll("#md span").forEach(b=>{{b.className=b.dataset.m==MODE?"on":"";b.onclick=()=>{{if(b.dataset.m=="o"&&!D.oq.length)return;MODE=b.dataset.m;document.querySelectorAll("#md span").forEach(x=>x.className=x==b?"on":"");run(()=>{{chipsH();drawH()}})}}}});run(()=>{{chipsH();drawH()}});
let PV=1;try{{PV=localStorage.getItem("vp")==="0"?0:1}}catch(e){{}}
const drawV=()=>{{const s0=document.getElementById("vs"),svg=s0.cloneNode(false);s0.replaceWith(svg);const po=PV&&(D.vp||[]).length,W=WW,H=WW<600?260:280,L=WW<600?34:44,R=po?74:40,T=10,B=24,v=D.v,n=v.length;
 let sm=0;for(let i=11;i<n;i++){{let a=0;for(let j=i-11;j<=i;j++)a+=v[j][1];sm=Math.max(sm,a)}}const hi=Math.ceil(Math.max(...v.map(d=>d[1]),sm/10)/1e4)*1e4,X=i=>L+i*(W-L-R)/(n-1),Y=x=>T+(hi-x)/hi*(H-T-B);axis(svg,W,H,L,R,T,B,0,hi,x=>(x/1e4).toFixed(0)+"萬",hi/1e4);
 const bw=Math.max(1,(W-L-R)/n-1.2);v.forEach((d,i)=>{{el("rect",{{x:X(i)-bw/2,y:Y(d[1]),width:bw,height:H-B-Y(d[1]),fill:"#b9a6e3"}},svg);
  if(d[0].endsWith("-01")){{const t=el("text",{{x:X(i),y:H-6,"font-size":10,fill:"#888","text-anchor":"middle"}},svg);t.textContent=d[0].slice(2,4)}}}});
 const s=[];for(let i=11;i<n;i++){{let a=0;for(let j=i-11;j<=i;j++)a+=v[j][1];s.push([i,a])}};const hi2=hi*10,Y2=x=>T+(hi2-x)/hi2*(H-T-B),PQ=[];
 if(D.vp){{let c=null;const M=Object.fromEntries(D.vp.map(z=>[z[0],z]));v.forEach((d,i)=>{{c=M[d[0]]||c;PQ[i]=c}})}}
 el("polyline",{{points:s.map(([i,a])=>X(i).toFixed(1)+","+Y2(a).toFixed(1)).join(" "),fill:"none",stroke:"#5a32a3","stroke-width":2.2}},svg);
 Array.from({{length:hi/1e4}},(_,k)=>(k+1)*1e5).forEach(x=>{{const t=el("text",{{x:W-R+4,y:Y2(x)+3,"font-size":10,fill:"#5a32a3"}},svg);t.textContent=(x/1e4)+"萬"}});
 if(po){{const P=D.vp.map(z=>[v.findIndex(d=>d[0]==z[0]),z[1]]).filter(z=>z[0]>=0),pl=Math.floor(Math.min(...P.map(z=>z[1]))/20)*20,ph=Math.ceil(Math.max(...P.map(z=>z[1]))/20)*20,PY=x=>T+(ph-x)/(ph-pl)*(H-T-B);
  el("polyline",{{points:P.map(z=>X(z[0]).toFixed(1)+","+PY(z[1]).toFixed(1)).join(" "),fill:"none",stroke:"#fff","stroke-width":4.5,opacity:.75}},svg);el("polyline",{{id:"vpp",points:P.map(z=>X(z[0]).toFixed(1)+","+PY(z[1]).toFixed(1)).join(" "),fill:"none",stroke:"#00838f","stroke-width":2.3,"stroke-dasharray":"6 4"}},svg);
  for(let x=pl;x<=ph;x+=20){{const t=el("text",{{x:W-4,y:PY(x)+3,"font-size":10,fill:"#00838f","text-anchor":"end"}},svg);t.textContent=x}}}}
 const S=Object.fromEntries(s),VM={{}};let vp=-99;(D.vm||[]).forEach(([k,z],j)=>{{const i=v.findIndex(d=>d[0]==k);if(i<0)return;VM[i]=z;const y=S[i]?Y2(S[i]):Y(v[i][1]);vmk(svg,X(i),y,z);const last=j==D.vm.length-1;if(last||X(i)-vp>(WW<600?70:58)&&X(n-1)-X(i)>70){{vp=X(i);const t=el("text",{{x:Math.min(X(i),W-R-26),y:y-12,"font-size":10.5,"font-weight":700,fill:VK[z][0],"text-anchor":"middle",stroke:"#fff","stroke-width":3,"paint-order":"stroke","pointer-events":"none"}},svg);t.textContent=VK[z][1]+(last&&z=="o"?"(觀察)":"")}}}});hover(svg,W,L,R,n,i=>"<b>"+v[i][0].replace("-","/")+"</b> 當月 "+v[i][1].toLocaleString()+" 棟"+(S[i]?"　近 12 月合計 "+(S[i]/1e4).toFixed(1)+" 萬棟":"")+vmT(VM[i])+(po&&PQ[i]?"<br><span style='color:#00838f'>房價指數 <b>"+PQ[i][1].toFixed(1)+"</b>("+PQ[i][3]+(PQ[i][2]==null?"":",年"+(PQ[i][2]<0?"減 ":"增 ")+Math.abs(PQ[i][2]).toFixed(1)+"%")+")</span>":""),document.getElementById("vr"));
 const b=document.querySelector("#vpb span");b.className=PV?"on":"";b.textContent=PV?"✓ 疊加房價":"疊加房價";document.getElementById("vpl").style.display=PV?"":"none";b.onclick=()=>{{PV=1-PV;try{{localStorage.setItem("vp",PV)}}catch(e){{}}document.getElementById("vr").textContent="手指/滑鼠移到圖上看數字";drawV()}};b.onkeydown=e=>{{if(e.key=="Enter"||e.key==" "){{e.preventDefault();b.click()}}}}}};run(drawV);
run(function(){{const svg=document.getElementById("ks");if(!svg)return;const rd=document.getElementById("kr"),b=D.bk,n=b.length,W=WW,m=WW<600,L=36,R=12,T=16,H1=m?200:230,T4=T+H1+28,H4=m?92:104,T2=T4+H4+28,H2=m?74:84,T3=T2+H2+28,H3=m?54:64,H=T3+H3+20;
 svg.setAttribute("viewBox","0 0 "+W+" "+H);const X=i=>L+i*(W-L-R)/(n-1),hw=(W-L-R)/(n-1)/2,PU="#5a32a3",OR="#e67e22";
 const all=[];b.forEach(r=>[r[1],r[3],r[11]].forEach(v=>v!=null&&all.push(v)));const lo=Math.floor(Math.min(...all)/5)*5,hi=Math.ceil(Math.max(...all)/5)*5,Y=v=>T+(hi-v)/(hi-lo)*H1;
 const mx=Math.ceil(Math.max(...b.map(r=>Math.abs(r[2]||0)))),Y2=v=>T2+(mx-v)/(2*mx)*H2,xm=Math.ceil(Math.max(...b.map(r=>r[5]||0))/100)*100,Y3=v=>T3+(1-v/xm)*H3;
 const tx=(x,y,t,o)=>{{const e=el("text",Object.assign({{x:x,y:y,"font-size":10,fill:"#999"}},o||{{}}),svg);e.textContent=t;return e}};
 b.forEach((r,i)=>{{if(r[8]){{const x=Math.max(L,X(i)-hw),x2=Math.min(W-R,X(i)+hw);el("rect",{{x:x,y:T,width:x2-x+.4,height:T3+H3-T,fill:"#e8e8ee"}},svg)}}}});
 const gl=(y,t,z)=>{{el("line",{{x1:L,x2:W-R,y1:y,y2:y,stroke:z?"#888":"#e9e9ef"}},svg);tx(L-5,y+3,t,{{"text-anchor":"end"}})}};
 for(let v=lo;v<=hi;v+=5)gl(Y(v),v+"%",v==0);[mx,0,-mx].forEach(v=>gl(Y2(v),v+"%",v==0));const vv=b.map(r=>r[13]).filter(v=>v!=null),vx=Math.ceil(Math.max(...vv.map(Math.abs))/20)*20,Y4=v=>T4+(vx-v)/(2*vx)*H4;[vx,0,-vx].forEach(v=>gl(Y4(v),v+"%",v==0));[xm,0].forEach(v=>gl(Y3(v),v,v==0));
 const hd={{fill:"#555","font-weight":700}};tx(L+2,T-5,"房仲、房價年增率",hd);tx(L+2,T4-6,"成交量年增率(近 6 個月)",hd);tx(L+2,T2-6,"房仲季增率",hd);tx(L+2,T3-6,"每季退會家數",hd);
 b.forEach((r,i)=>{{if(r[0].endsWith("Q1")&&(+r[0].slice(0,4))%(m?3:2)==0)tx(X(i),T3+H3+14,r[0].slice(0,4),{{"text-anchor":"middle",fill:"#888"}});
  if(r[13]!=null)el("rect",{{x:X(i)-hw*.75,width:hw*1.5,y:Math.min(Y4(0),Y4(r[13])),height:Math.max(.8,Math.abs(Y4(r[13])-Y4(0))),fill:r[13]<0?"#9fb8d9":"#4f81bd"}},svg);
  if(r[2]!=null)el("rect",{{x:X(i)-hw*.75,width:hw*1.5,y:Math.min(Y2(0),Y2(r[2])),height:Math.max(.8,Math.abs(Y2(r[2])-Y2(0))),fill:r[2]<0?"#2e9e5b":"#d9534f"}},svg);
  if(r[5]!=null)el("rect",{{x:X(i)-hw*.75,width:hw*1.5,y:Y3(r[5]),height:Y3(0)-Y3(r[5]),fill:r[9]?"#c3c9d4":"#8a94a6"}},svg)}});
 const fo=b.findIndex(r=>r[5]!=null);if(fo>4)tx((L+X(fo))/2,Y3(0)-8,"2015 年起才有",{{"text-anchor":"middle"}});
 const pl=(k,c)=>el("polyline",{{points:b.map((r,i)=>r[k]==null?"":X(i).toFixed(1)+","+Y(r[k]).toFixed(1)).filter(x=>x).join(" "),fill:"none",stroke:c,"stroke-width":2.2}},svg);
 el("polyline",{{points:b.map((r,i)=>r[11]==null?"":X(i).toFixed(1)+","+Y(r[11]).toFixed(1)).filter(x=>x).join(" "),fill:"none",stroke:"#0899b8","stroke-width":1.9,"stroke-dasharray":"5 3"}},svg);pl(3,OR);pl(1,PU);el("circle",{{cx:X(n-1),cy:Y(b[n-1][1]),r:3,fill:PU}},svg);
 const dot=(x,y,c)=>el("circle",{{cx:x,cy:y,r:5.5,fill:c,stroke:"#fff","stroke-width":1.6}},svg),lb=(x,y,t,c)=>tx(x,y,t,{{fill:c,"font-size":10.5,"font-weight":700,"text-anchor":"middle",stroke:"#fff","stroke-width":3,"paint-order":"stroke"}});
 b.forEach((r,i)=>{{if(r[6])el("circle",{{cx:X(i),cy:Y2(0),r:4,fill:"#fff",stroke:"#ef7d00","stroke-width":2.2}},svg);
  if(r[10]){{dot(X(i),Y(r[1]),"#1e8449");lb(X(i)+14,Y(r[1])+17,"回穩","#1e8449")}}
  if(r[7]){{dot(X(i),Y(r[1]),"#e60000");lb(X(i)+8,Y(r[1])-10,"確認","#e60000")}}}});
 const line=k=>{{const o=[];b.forEach((r,i)=>r[k]!=null&&o.push([X(i),Y(r[k])]));return o}},ob=obs([line(1),line(3),line(11)]);b.forEach((r,i)=>{{if(r[10]||r[7])for(let k=-14;k<=30;k+=4)for(let z=0;z<3;z++)ob.push([X(i)+k,Y(r[1])+(r[10]?14:-13)])}});b.forEach((r,i)=>{{if(r[12]){{el("rect",{{x:X(i)-5,y:Y(r[3])-5,width:10,height:10,rx:2,fill:MK[r[12]][0],stroke:"#fff","stroke-width":1.6}},svg);for(let k=0;k<3;k++)ob.push([X(i),Y(r[3])])}}}});b.forEach((r,i)=>{{if(r[15]||r[16])for(let k=0;k<4;k++)ob.push([X(i),Y(r[11])])}});
 const star=(x,y)=>{{let p="";for(let k=0;k<10;k++){{const a=Math.PI*k/5,q=k%2?3.4:8;p+=(k?"L":"M")+(x+q*Math.sin(a)).toFixed(1)+" "+(y-q*Math.cos(a)).toFixed(1)}}el("path",{{d:p+"Z",fill:"#b8560a",stroke:"#fff","stroke-width":1.3}},svg)}};
 b.forEach((r,i)=>{{if(r[15])el("rect",{{x:X(i)-4.5,y:Y(r[11])-4.5,width:9,height:9,rx:2,fill:"#fff",stroke:MK[r[15]][0],"stroke-width":2.4}},svg)}});b.forEach((r,i)=>{{if(r[16])star(X(i),Y(r[11]))}});
 b.forEach((r,i)=>{{if(r[16])mkL(svg,X(i),Y(r[11]),"L",W,ob,"實價落底");if(r[15]=="g")mkL(svg,X(i),Y(r[11]),"g",W,ob,"實價確認")}});
 b.forEach((r,i)=>{{if(r[12])mkL(svg,X(i),Y(r[3]),r[12],W,ob,{{r:"房價在跌",o:"房價觀察",g:"房價止穩"}}[r[12]])}});
 {{const vb=[];b.forEach((r,i)=>r[14]&&vb.push([i,r[14]]));vb.forEach(([i,z])=>{{const v=b[i][13],y=Y4(v)+(v<0?10:-10);vmk(svg,X(i),Math.max(T4-2,Math.min(T4+H4+2,y)),z)}});let px=-99;vb.forEach(([i,z],k)=>{{const last=k==vb.length-1;if(!last&&(m||X(i)-px<46||vb[k+1]&&X(vb[vb.length-1][0])-X(i)<60))return;px=X(i);const v=b[i][13],y=Y4(v)+(v<0?25:-18),t=tx(last?Math.min(X(i),W-R-24):X(i),Math.max(T4+8,Math.min(T4+H4+13,y)),VK[z][1]+(last&&z=="o"?"(觀察)":""),{{fill:VK[z][0],"font-size":10.5,"font-weight":700,"text-anchor":"middle",stroke:"#fff","stroke-width":3,"paint-order":"stroke"}})}})}}
 const sg=v=>(v>0?"+":"")+v.toFixed(1)+"%",pr=b.map((r,i)=>b.slice(Math.floor(i/4)*4,Math.floor(i/4)*4+4).map(z=>z[3]).find(v=>v!=null));
 const cb=i=>{{const r=b[i];return "<b>"+r[0]+"</b> <span style='color:"+PU+"'>"+r[4].toLocaleString()+" 家"+(r[1]==null?"":",年增 "+sg(r[1]))+"</span>"+(r[2]!=null?"　<span style='color:"+(r[2]<0?"#2e9e5b":"#d9534f")+"'>季增 "+sg(r[2])+"</span>":"")+(r[5]!=null?"　<span style='color:#5f6b7e'>"+(r[9]?"本季到目前":"")+"退會 "+r[5]+" 家</span>":"")+(r[3]!=null?"　<span style='color:"+OR+"'>房價年增 "+sg(r[3])+"</span>":pr[i]!=null&&+r[0].slice(0,4)<2021?"　<span style='color:"+OR+"'>房價全年 "+sg(pr[i])+"</span>":"")+(r[12]?" <b style='color:"+MK[r[12]][0]+"'>■ "+{{r:"在跌",o:"觀察",g:"止穩"}}[r[12]]+"</b>":"")+(r[11]!=null?"　<span style='color:#067a94'>實價登錄 "+sg(r[11])+"</span>"+(r[16]?" <b style='color:#b8560a'>★ 落底</b>":"")+(r[15]?" <b style='color:"+MK[r[15]][0]+"'>□ "+{{r:"在跌",o:"觀察",g:"落底確認"}}[r[15]]+"</b>":""):"")+(r[13]!=null?"　<span style='color:#3a6ea5'>成交量年增 "+sg(r[13])+"</span>"+vmT(r[14]):"")+(r[6]?" <b style='color:#ef7d00'>○ 季增轉正</b>":"")+(r[10]?" <b style='color:#1e8449'>● 回穩</b>":"")+(r[7]?" <b style='color:#e60000'>● 年增轉正(確認)</b>":"")}};
 rd.innerHTML=cb(n-1);hover(svg,W,L,R,n,cb,rd)}});
run(function(){{const S=D.st;if(!S||!S.c)return;const svg0=document.getElementById("msv");let cur=svg0;const PU="#5a32a3",OR="#e67e22",GR="#1e8449";
 function list(c){{const o=document.getElementById("dl"),a=(S.t||{{}})[c]||[];if(!a.length){{o.innerHTML="<div class=nt>"+esc(c)+"各鄉鎮市區每季成交太少,不判斷。</div>";return}}
  const G=[["g","🟢 回穩或已轉正","#176b39"],["o","🟠 待觀察(比最深時好,但還跌超過 5%)","#c05e00"],["r","🔻 還在跌","#a61b1b"],["n","上漲或小跌","#555"]];
  o.innerHTML="<h3 style='margin-top:12px'>🏘 "+esc(c)+"各鄉鎮市區價格</h3><div class=sl>"+G.map(g=>{{const r=a.filter(x=>x[1]==g[0]);return r.length?"<div><b style='color:"+g[2]+"'>"+g[1]+"</b>"+r.map(x=>"<button type=button class='cb db' data-t='"+esc(x[0])+"'>"+esc(x[0])+(x[6]?"＊":"")+" <small>"+esc(x[3])+"</small></button>").join("")+"</div>":""}}).join("")+"</div><div class=hint>👉 點一個區看走勢,再點一次回到縣市。＊每季成交不到 50 筆,跳動大,參考就好</div>";
  o.querySelectorAll(".db").forEach(b=>b.onclick=()=>{{const on=b.classList.contains("on");draw(c,on?null:b.dataset.t);document.getElementById("mt").scrollIntoView({{behavior:"smooth",block:"nearest"}})}})}}
 let LC=null;
 function draw(c,t){{let d=S.c[c];if(!d)return;if(LC!=c){{list(c);LC=c}}const tt=t&&(S.t[c]||[]).find(x=>x[0]==t);if(tt)d={{p:tt[4],pe:tt[5],b:d.b,be:d.be}};
  document.querySelectorAll("#dl .db").forEach(b=>b.classList.toggle("on",!!tt&&b.dataset.t==t));
  const sv=cur.cloneNode(false);cur.replaceWith(sv);cur=sv;document.getElementById("mt").textContent=tt?"📈 "+c+t+":價格年增(兩季平均)和全縣市房仲":"📈 "+c+":價格和房仲年增減";
  document.querySelectorAll("#stc .cb[data-c]").forEach(b=>b.classList.toggle("on",b.dataset.c==c));
  const n=S.ax.length,W=WW,H=WW<600?230:250,L=38,R=12,T=10,B=22,v=d.p.concat(d.b).filter(x=>x!=null),st=(Math.max(...v)-Math.min(...v))>45?10:5,lo=Math.floor(Math.min(0,...v)/st)*st,hi=Math.ceil(Math.max(0,...v)/st)*st,X=i=>L+i*(W-L-R)/(n-1),Y=x=>T+(hi-x)/(hi-lo)*(H-T-B);
  axis(sv,W,H,L,R,T,B,lo,hi,x=>x.toFixed(0)+"%",(hi-lo)/st);el("line",{{x1:L,x2:W-R,y1:Y(0),y2:Y(0),stroke:"#888"}},sv);
  S.ax.forEach((a,i)=>{{if(a.endsWith("Q1")&&(WW>=600||(+a.slice(0,4))%2==0)){{const t=el("text",{{x:X(i),y:H-6,"font-size":10,fill:"#888","text-anchor":"middle"}},sv);t.textContent=a.slice(0,4)}}}});
  const pl=(a,k)=>{{let seg=[];const out=()=>{{if(seg.length)el("polyline",{{points:seg.join(" "),fill:"none",stroke:k,"stroke-width":2.2}},sv);seg=[]}};a.forEach((x,i)=>x==null?out():seg.push(X(i).toFixed(1)+","+Y(x).toFixed(1)));out()}};
  pl(d.p,OR);pl(d.b,PU);const used=obs([d.p,d.b].map(a=>a.map((v,i)=>v==null?null:[X(i),Y(v)])));[[d.p,d.pe],[d.b,d.be]].forEach(([a,e])=>e.forEach(m=>{{if(a[m[0]]!=null)for(let k=0;k<3;k++)used.push([X(m[0]),Y(a[m[0]])])}}));const dt=(a,e,k)=>{{e.forEach(([i,z])=>{{if(a[i]!=null)el("circle",{{cx:X(i),cy:Y(a[i]),r:5,fill:MK[z][0],stroke:k,"stroke-width":2}},sv)}})}},lb=(a,e)=>{{const m=e.slice(-1)[0];if(m&&a[m[0]]!=null&&n-1-m[0]<7)mkL(sv,X(m[0]),Y(a[m[0]]),m[1],W,used)}};dt(d.p,d.pe,OR);dt(d.b,d.be,PU);(d.lo||[]).forEach(i=>{{if(d.p[i]!=null)dia(sv,X(i),Y(d.p[i]))}});lb(d.p,d.pe);lb(d.b,d.be);{{const i=(d.lo||[]).slice(-1)[0];if(i!=null&&d.p[i]!=null&&n-1-i<7)mkL(sv,X(i),Y(d.p[i]),"b",W,used,"低點訊號")}}
  const sg=x=>x==null?"—":(x>0?"+":"")+x.toFixed(1)+"%",rd=document.getElementById("mr"),cb=i=>"<b>"+S.ax[i]+"</b> <span style='color:"+OR+"'>單價年增 "+sg(d.p[i])+mkT(d.pe,i)+loT(d.lo,i)+"</span>　<span style='color:"+PU+"'>房仲年增 "+sg(d.b[i])+mkT(d.be,i)+"</span>"+(d.v&&d.v[i]!=null?"　<span style='color:#1565c0'>成交量年增 "+sg(d.v[i])+"</span>":"");
  let k=n-1;while(k>0&&d.p[k]==null)k--;if(!d.p.some(x=>x!=null))k=n-1;rd.innerHTML=cb(k)+(k<n-1?"<br><b>"+S.ax[n-1]+"</b> <span style='color:"+PU+"'>房仲年增 "+sg(d.b[n-1])+mkT(d.be,n-1)+"</span>":"");hover(sv,W,L,R,n,cb,rd)}}
 const box=document.getElementById("mbox"),home=document.getElementById("mh"),shut=()=>{{box.hidden=true;OC=null;document.querySelectorAll("#stc .cb.on").forEach(x=>x.classList.remove("on"));document.querySelectorAll("#stt tr.pk").forEach(x=>x.classList.remove("pk"))}};let OC=null;
 const open=(c,at)=>{{at.after(box);box.hidden=false;OC=c;draw(c);const r=box.getBoundingClientRect();if(r.top<0||r.top>innerHeight*.45)box.scrollIntoView({{behavior:"smooth",block:"start"}})}};
 document.querySelectorAll("#stc .cb[data-c]").forEach(b=>b.onclick=()=>{{if(OC==b.dataset.c)return shut();document.querySelectorAll("#stt tr.pk").forEach(x=>x.classList.remove("pk"));open(b.dataset.c,b.parentNode)}});
 document.querySelectorAll("#stt tr[data-c]").forEach(t=>t.addEventListener("click",()=>{{if(OC==t.dataset.c){{shut();t.classList.add("pk")}}else open(t.dataset.c,home)}}));
 document.getElementById("mx").onclick=()=>{{const g=box.previousElementSibling;shut();if(g&&g.getBoundingClientRect().top<0)g.scrollIntoView({{block:"center"}})}}}});
function esc(t){{return String(t).replace(/[&<>"']/g,c=>({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}})[c])}}
function pc(v){{return v==null?"<td data-v=''>—</td>":"<td data-v='"+v+"' class="+(v>0?"up":v<0?"dn":"")+">"+(v>0?"+":"")+v.toFixed(1)+"%</td>"}}
function nm(v,d){{return "<td data-v='"+(v==null?"":v)+"'>"+(v==null?"—":(d?v.toFixed(d):v.toLocaleString()))+"</td>"}}
function sortable(tb){{const hs=tb.querySelectorAll("th");hs.forEach((h,c)=>h.onclick=()=>{{
 const dir=h.classList.contains("d")?1:-1;hs.forEach(x=>x.classList.remove("a","d"));h.classList.add(dir>0?"a":"d");
 const rows=[...tb.querySelectorAll("tr")].slice(1);
 const key=r=>{{const td=r.children[c];if(!td)return null;const v=td.dataset.v;if(v!==undefined)return v===""?null:+v;return td.textContent}};
 rows.sort((a,b)=>{{const x=key(a),y=key(b);if(x===null)return 1;if(y===null)return -1;return (typeof x=="number"?x-y:String(x).localeCompare(String(y),"zh-Hant"))*dir}});
 const pa=rows[0].parentNode;rows.forEach(r=>pa.appendChild(r))}})}}
const PS=D.ps,PC=["#5a32a3","#e67e22","#16a085","#c0392b","#2e86c1","#b7950b","#d6569b","#5d8a3a"];
function lines(id,rid,qs,S,col,fmt,dec,shade){{const o=document.getElementById(id),sv=o.cloneNode(false);o.replaceWith(sv);const rd=document.getElementById(rid),ks=Object.keys(S),n=qs.length,W=WW,H=WW<600?270:310,L=44,R=12,T=12,B=24,v=ks.flatMap(k=>S[k]).filter(x=>x!=null);
 rd.style.minHeight="";if(!v.length){{rd.innerHTML="<b>還沒有資料</b>,執行 House dashboard 後就會出現";return}}
 const mx=Math.max(...v),mn=dec?Math.min(...v):0,rg=(mx-mn)||1,p=Math.pow(10,Math.floor(Math.log10(rg/4))),st=[1,2,5,10].map(x=>x*p).find(x=>rg/x<=6),lo=Math.floor(mn/st)*st,hi=Math.max(lo+st,Math.ceil(mx/st)*st),X=i=>L+i*(W-L-R)/(n-1),Y=x=>T+(hi-x)/(hi-lo)*(H-T-B);
 if(shade>0)el("rect",{{x:L,y:T,width:X(shade)-L,height:H-T-B,fill:"#ededf2"}},sv);
 axis(sv,W,H,L,R,T,B,lo,hi,x=>x.toLocaleString(),Math.round((hi-lo)/st));
 qs.forEach((q,i)=>{{if(q.endsWith("Q1")&&(WW>=600||n<30||(+q.slice(0,4))%2==0)){{const t=el("text",{{x:X(i),y:H-6,"font-size":10,fill:"#888","text-anchor":"middle"}},sv);t.textContent=q.slice(0,4)}}}});
 ks.forEach(k=>{{let g=[];const out=()=>{{if(g.length>1)el("polyline",{{points:g.join(" "),fill:"none",stroke:col[k],"stroke-width":k=="全國"?2.8:2.1,"stroke-linejoin":"round"}},sv);g=[]}};S[k].forEach((x,i)=>x==null?out():g.push(X(i).toFixed(1)+","+Y(x).toFixed(1)));out()}});
 const cb=i=>"<b>"+qs[i]+"</b> "+ks.map(k=>"<span style='color:"+col[k]+";white-space:nowrap'>"+esc(k)+" "+(S[k][i]==null?"—":fmt(S[k][i]))+"</span>").join("　");
 let z=n-1;while(z>0&&ks.every(k=>S[k][z]==null))z--;rd.innerHTML=cb(z);hover(sv,W,L,R,n,cb,rd)}}
const f1=x=>x.toFixed(1)+" 萬",f0=x=>x.toLocaleString();
function seg(box,fn){{const a=[...box.children];a.forEach(b=>b.onclick=()=>{{a.forEach(x=>x.classList.toggle("on",x==b));fn(b)}})}}
function pick(box,ks,cur,fn){{box.innerHTML="";ks.forEach(k=>{{const s=document.createElement("span");s.textContent=k;const c=COL[k]||"#5a32a3";s.style.borderColor=c;const set=()=>{{[...box.children].forEach(x=>{{const o=x.textContent==cur,cc=COL[x.textContent]||"#5a32a3";x.style.background=o?cc:"";x.style.color=o?"#fff":cc}})}};s.onclick=()=>{{cur=k;set();fn(k)}};box.appendChild(s);s._s=set}});box.children[0]&&box.children[0]._s()}}
let PG=1,gsync=()=>{{}};const gseg=id=>"<div class=md id="+id+"><span data-g=1"+(PG?" class=on":"")+">依集團合併</span><span data-g=0"+(PG?"":" class=on")+">依公司</span></div>",gnm=b=>PS.g[b]==null?"":"<br><small class=gn>"+esc(PS.B[PS.g[b]])+"</small>";document.addEventListener("click",e=>{{const q=e.target.closest&&e.target.closest(".col[data-b]");if(q){{const ip=q.closest("#pmp"),b=ip&&ip.dataset.bk?ip.dataset.bk.split("|"):null;showCo(q.dataset.k,+q.dataset.b,+q.dataset.y,e.clientY,b?()=>showPJ(b[0],b[1]||undefined,e.clientY):null);return}}const r=e.target.closest&&e.target.closest(".pl .gx");if(r){{const n=r.nextElementSibling;n.hidden=!n.hidden;r.classList.toggle("op",!n.hidden)}}}});function pieH(key,y){{const a=(PS.pie[key]||[])[y+PG*2];if(!a||!a[0])return "<div class=nt>"+(PS.last&&PS.pie[key.split("|")[0]]?(y?"沒有備查資料。":"近一年沒有新備查的建案。"):"建商資料要等 House dashboard 執行後才會出現。")+"</div>";
 const [T,C,top,nb]=a,ot=T-top.reduce((s,x)=>s+x[1],0),oc=C-top.reduce((s,x)=>s+x[2],0),L=top.filter(x=>x[1]>0).map((x,i)=>[PS.B[x[0]],x[1],x[2],PC[i],x[3],x[0]]);if(ot>0)L.push(["其他 "+(nb-top.length)+" 家",ot,oc,"#c9c9d3"]);
 let g=0,s="";const pt=(t,r)=>(105+r*Math.sin(t*6.283185)).toFixed(1)+" "+(105-r*Math.cos(t*6.283185)).toFixed(1);
 L.forEach((x,i)=>{{const f=x[1]/T,m=g+f/2;s+=f>.9999?"<circle data-i="+i+" cx=105 cy=105 r=100 fill='"+x[3]+"'/>":"<path data-i="+i+" d='M105 105L"+pt(g,100)+"A100 100 0 "+(f>.5?1:0)+" 1 "+pt(g+f,100)+"Z' fill='"+x[3]+"' stroke='#fff' stroke-width=1.5></path>";if(f>=.06){{const q=pt(m,68).split(" ");s+="<text x="+q[0]+" y="+(+q[1]+4)+" text-anchor=middle font-size=12 font-weight=700 pointer-events=none fill='"+(x[3]=="#c9c9d3"?"#333":"#fff")+"'>"+(f*100).toFixed(0)+"%</text>"}}g+=f}});
 return "<div class=tip data-b='"+T.toLocaleString()+" 戶・"+C+" 案・"+nb+(PG?" 個建商/集團":" 家建商")+"'>"+T.toLocaleString()+" 戶・"+C+" 案・"+nb+(PG?" 個建商/集團":" 家建商")+"</div><div class=pie><svg viewBox='0 0 210 210' role=img aria-label=建商佔比>"+s+"</svg><div class=pl>"+L.map((x,i)=>"<div data-i="+i+(x[4]?" class=gx":"")+" data-t='<b style=&quot;color:"+(x[3]=="#c9c9d3"?"#555":x[3])+"&quot;>"+esc(esc(x[0]))+"</b> "+(x[1]/T*100).toFixed(1)+"%・"+x[1].toLocaleString()+" 戶・"+x[2]+" 案'><i style='background:"+x[3]+"'></i><span>"+esc(x[0])+(x[4]?" <em>"+x[4].length+" 家公司 ▾</em>":"")+"</span><b>"+(x[1]/T*100).toFixed(1)+"%</b><small>"+(x[5]==null?x[1].toLocaleString()+" 戶・"+x[2]+" 案":"<u class=col data-b="+x[5]+" data-k='"+esc(key)+"' data-y="+y+">"+x[1].toLocaleString()+" 戶・"+x[2]+" 案</u>")+"</small></div>"+(x[4]?"<div class=gm2 hidden>"+x[4].map(z=>"<span class=col role=button data-b="+z[0]+" data-k='"+esc(key)+"' data-y="+y+">"+esc(PS.B[z[0]])+" <small>"+z[1].toLocaleString()+" 戶・"+z[2]+" 案 ›</small></span>").join("")+"</div>":"")).join("")+"<div><i></i><span>合計</span><b></b><small>"+T.toLocaleString()+" 戶・"+C+" 案</small></div></div></div>"}}
let NR=window.NEAR0||null;function near(){{return NR?Promise.resolve(NR):fetch("near.json").then(r=>r.ok?r.json():null).then(j=>NR=j).catch(()=>null)}}
const NCX={{}};function nearC(c){{return near().then(N=>{{const l=PS.lt[c];if(!N||!l||NCX[c])return N;NCX[c]=1;const X=window.NEARX0;if(X){{Object.assign(N.p,X[l]||{{}});return N}}return fetch("near_"+l+".json").then(r=>r.ok?r.json():{{}}).then(p=>{{Object.assign(N.p,p);return N}}).catch(()=>{{NCX[c]=0;return N}})}})}}
let CS0=window.CASE0||null;function cases(){{return CS0?Promise.resolve(CS0):fetch("case.json").then(r=>r.ok?r.json():null).then(j=>CS0=j).catch(()=>null)}}
function openPM(h,y0){{const m=document.getElementById("pm");if(m.hidden&&pmTall()){{m.style.alignItems="flex-start";m.style.paddingTop=Math.max(12,(y0||200)-160)+"px";m.firstChild.style.maxHeight="none"}}document.getElementById("pmc").innerHTML=h;m.hidden=false;pmFit();m.firstChild.scrollTop=0;if(!pmTall())document.body.style.overflow="hidden"}}
/* 某家公司(或集團)的備查建案清單;k = 縣市、縣市|區、全國、六都 */
function showCo(k,b,y,y0,back,X){{const g=PS.g,ok=z=>z==b||g[z]==b,p=k.split("|"),c0=p[0],d0=p[1],wide=c0=="全國"||c0=="六都",six=["臺北市","新北市","桃園市","臺中市","臺南市","高雄市"],grp=Object.values(g).includes(b);
 openPM((back?"<button type=button id=pbk>← 回上一頁</button>":"")+"<h3>"+(X?esc(X.t):"🏢 "+esc(PS.B[b])+"・"+esc(k.replace("|","")))+"</h3>"+(X&&X.n?"<div class=hint>"+esc(X.n)+"</div>":"")+"<div id=col class=hint>讀取建案清單…</div>",y0);const bk=document.getElementById("pbk");if(bk)bk.onclick=back;
 cases().then(C=>{{const o=document.getElementById("col");if(!o)return;o.className="";if(!C){{o.innerHTML="<div class=nt>建案清單要等 House dashboard 執行後才會出現。</div>";return}}
  let yy=y,ff=0,NN=null;const pjx={{}};const all=Object.keys(C).filter(c=>c0=="全國"||(wide?six.includes(c):c==c0)).flatMap(c=>C[c].filter(r=>(X?X.u.has(r[5]):ok(r[2]))&&(!d0||r[1]==d0)).map(r=>[c,r]));
  const deal=(c,r)=>{{const q=c+r[1];if(!pjx[q]){{pjx[q]={{}};((PS.pj[c]||{{}})[r[1]]||[]).forEach(x=>{{if(x[7])pjx[q][x[7]]=x}})}}return pjx[q][r[5]]}};
  o.innerHTML="<div class=md id=coy><span data-y=0"+(yy?"":" class=on")+">近一年</span><span data-y=1"+(yy?" class=on":"")+">2021 年 7 月至今</span></div><div class=md id=cof hidden><span data-f=0 class=on>全部</span><span data-f=1>🚇 1 公里內有捷運(含興建中)</span><span data-f=2>🌳 1 公里內有公園</span>"+CVF+"</div><div id=cot></div><div class=nt>建案來自建商的備查資料,<b>不等於已開賣</b>。單價是近一年成交的中位數,含車位;「—」是近一年查不到成交。按表頭可排序。"+(grp?"集團是市場整理,不是官方名單。":"")+"</div>";
  const dr=()=>{{const L=all.filter(([c,r])=>(yy||r[4]>PS.yr)&&(!ff||NN&&NN.p[r[5]]&&hasT(NN.p[r[5]],NN,ff))).sort((a,b)=>a[1][4]<b[1][4]?1:-1),R=L.slice(0,150),mc=new Set(L.map(x=>x[1][2])).size>1;
   document.getElementById("cot").innerHTML="<b style='font-size:14px'>"+L.length+" 案・"+L.reduce((s,x)=>s+(x[1][3]||0),0).toLocaleString()+" 戶</b> <span class=hint>👉 點案名看地圖和周邊;點標籤看站名、館名、公園面積</span>"+(L.length>150?"<small>(列出最新的 150 案)</small>":"")+(R.length?"<div class=w><table class=st id=cobt><tr><th>案名</th>"+(d0?"":"<th>"+(mc?"區・公司":"區")+"</th>")+(mc&&d0?"<th>公司</th>":"")+"<th>戶數</th><th>萬/坪</th><th>備查日</th></tr>"+R.map(([c,r],i)=>{{const x=deal(c,r);return "<tr><td class=pn data-i="+i+"><u>"+esc(r[0])+"</u>"+tags([0,0,0,0,0,0,0,r[5]],NN)+"</td>"+(d0?"":"<td>"+esc((wide?c.slice(0,2):"")+r[1])+(mc?"<br><small>"+esc(PS.B[r[2]])+"</small>":"")+"</td>")+(mc&&d0?"<td>"+esc(PS.B[r[2]])+"</td>":"")+nm(r[3])+nm(x?x[4]:null,1)+"<td data-v="+r[4].replace(/-/g,"")+">"+r[4].slice(2,7).replace("-","/")+"</td></tr>"}}).join("")+"</table></div>":"<div class=nt>沒有符合的建案。"+(yy?"":"可以改看「2021 年 7 月至今」。")+"</div>");
   const t=document.getElementById("cobt");if(t){{sortable(t);t.querySelectorAll("td.pn").forEach(z=>z.onclick=()=>{{const [c,r]=R[+z.dataset.i],x=(deal(c,r)||[r[0],r[2],0,0,null,null,r[3],r[5]]).slice(0,8);x[8]=r[1];x.ad=r[6];x.dt=r[4];showSite(c,r[1],x,y0,()=>showCo(k,b,yy,y0,back,X))}})}}}};
  dr();seg(document.getElementById("coy"),z=>{{yy=+z.dataset.y;dr()}});seg(document.getElementById("cof"),z=>{{ff=+z.dataset.f;dr()}});
  (wide?near():nearC(c0)).then(N=>{{if(!N||!document.getElementById("cot"))return;NN=N;dr();document.getElementById("cof").hidden=!all.some(x=>N.p[x[1][5]])}})}})}}
const mt=x=>x<1000?x.toLocaleString()+" 公尺":(x/1000).toFixed(1)+" 公里";
function radar(o,K){{const R=150,mx=1000,g=o.g,kx=111320*Math.cos(g[0]*Math.PI/180);let h="<svg viewBox='-170 -165 340 330' role=img aria-label=周邊方位圖>";[1000,500].forEach(m=>{{const r=m/mx*R;h+="<circle r="+r+" fill='"+(m==500?"#efe9fb":"#f8f5fe")+"' stroke='#cdbdeb' stroke-dasharray='4 3'/><text y="+(-r+12)+" text-anchor=middle font-size=10 fill='#8a7bb0'>"+m+" 公尺</text>"}});
 h+="<text y=-155 text-anchor=middle font-size=10 fill='#888'>北</text>";let near=0;o.n.forEach((x,i)=>{{if(x[2]>1000)return;near++;const a=(x[4]-g[1])*kx/mx*R,b=-(x[3]-g[0])*110950/mx*R;h+="<g class=rp data-i="+i+" transform='translate("+a.toFixed(1)+","+b.toFixed(1)+")'><circle r=12 fill='#fff' stroke='#5a32a3'/><text text-anchor=middle y=5 font-size=13>"+K[x[0]][1]+"</text></g>"}});
 return near?h+"<circle r=6 fill='#d32f2f' stroke='#fff' stroke-width=2 /></svg>":""}}
let LC0=window.LIC0||null;function lics(){{return LC0?Promise.resolve(LC0):fetch("lic.json").then(r=>r.ok?r.json():null).then(j=>LC0=j).catch(()=>null)}}
function showSite(c,d,x,y0,back){{const D2=d||x[8],q=x[0].replace(/[?？□]/g,"")+" "+c+D2,m=document.getElementById("pmc");
 const top="<button type=button id=pbk>← 回建案清單</button><h3>📍 "+esc(x[0])+"</h3><div class=sm><div><small>位置</small><b>"+esc(c+D2)+"</b>"+(x.ad?"<br><small>"+esc(x.ad)+"</small>":"")+"</div><div><small>建商</small><b>"+(x[1]<0?"—":esc(PS.B[x[1]])+gnm(x[1]))+"</b></div><div><small>近一年單價</small><b>"+(x[4]==null?"—":x[4].toFixed(1)+" 萬/坪")+"</b></div><div><small>近一年總價</small><b>"+(x[5]==null?"—":x[5].toLocaleString()+" 萬")+"</b></div><div><small>近一年成交</small><b>"+x[3]+" 筆</b></div><div><small>總戶數</small><b>"+(x[6]==null?"—":x[6].toLocaleString()+" 戶")+"</b></div>"+(x.dt?"<div><small>備查日</small><b>"+x.dt.replace(/-/g,"/")+"</b></div>":"")+"</div>";
 const gm=(o)=>{{const p=o&&o.g[2]!=2?o.g[0]+","+o.g[1]:q+(o&&o.l?" "+o.l:x.ad?" "+x.ad:""),e=encodeURIComponent(p);return "<div class=gm><iframe title='Google 地圖' loading=lazy referrerpolicy=no-referrer-when-downgrade src='https://maps.google.com/maps?q="+e+"&z=16&hl=zh-TW&output=embed'></iframe></div><a class=gb target=_blank rel=noopener href='https://www.google.com/maps/search/?api=1&query="+e+"'>🗺 用 Google 地圖打開"+(o&&o.g[2]!=2?"(基地位置)":"(用案名搜尋)")+"</a>"}};
 m.innerHTML=top+"<div id=lc hidden style='background:#e7f6ea;color:#1a7f37;border-radius:8px;padding:5px 10px;margin:6px 0;font-weight:700;font-size:13.5px'></div><div id=nb class=hint>讀取周邊資料…</div>";lics().then(L=>{{const e=document.getElementById("lc"),t=L&&L[x[7]];if(e&&t){{e.hidden=false;e.textContent="✅ "+t.replace(/-/g,"/")+" 已取得使用執照"}}}});m.parentNode.scrollTop=0;document.getElementById("pbk").onclick=back||(()=>showPJ(c,d,y0));
 nearC(c).then(N=>{{const o=N&&N.p[x[7]],nb=document.getElementById("nb");if(!nb)return;nb.className="";
  if(!o){{nb.innerHTML="<div class=nt><b>還沒有這個建案的座標</b>,所以算不出周邊距離。"+(x[1]<0?"備查資料裡找不到同名建案,沒有地號可以定位。":"地號和路名都還查不到,之後更新會再試。")+"可以先看 Google 地圖。</div>"+gm(null);return}}
  const K=N.k,ap=o.g[2]==2,wk=v=>v>3000?"":"<small>走路約 "+Math.max(1,Math.round(v*1.3/80))+" 分</small>",G=[["🚇 交通",["mrt","mrc","tra","hsr"]],["🌳 公園",["park"]],["🏟️ 運動、藝文、圖書館",CV.map(z=>z[0])],["🏫 學校",["ele","jun","sen","uni"]],["🏬 商場、超市、超商",["mall","px","sup","conv"]]],id=k=>K.findIndex(z=>z[0]==k),ct=k=>o.c[id(k)]||0;
  const lack=G.flatMap(g=>g[1]).filter(k=>!N.have.includes(k)).map(k=>K[id(k)][2]);
  nb.innerHTML=(ap?"<div class=nt style='background:#fff4e5;border-color:#ef7d00'><b>⚠️ 位置是用「"+esc(o.l)+"」路名估的</b>,可能差幾百公尺,下面的距離只能當大概。</div>":"")
  +(()=>{{const a=n1k(o,N,"mrt"),b=n1k(o,N,"park"),cc=n1k(o,N,"mrc"),cy=ap||rough(cc),y=ap?"約 ":"";const cv=CV.map(z=>[z,n1k(o,N,z[0])]).filter(z=>z[1]);return a||b||cc||cv.length?"<div class=near1>"+(a?"<div class=m>🔔 1 公里內有捷運<b>🚇 "+y+km(a[2],y)+"</b>"+esc(a[1])+"</div>":"")+(cc?"<div class=c>🔔 1 公里內有興建中捷運<b>🚧 "+(cy?"約 ":"")+km(cc[2],cy)+"</b>"+esc(cc[1])+"<br><small>"+esc(cc[5]||"")+"</small></div>":"")+(b?"<div class=p>🔔 1 公里內有公園<b>🌳 "+y+km(b[2],y)+"</b>"+esc(b[1])+(b[5]?"<br><small>面積 "+ha(b[5])+"</small>":"")+"</div>":"")+(cv.length?"<div class=v>🔔 1 公里內有運動、藝文設施"+cv.map(([z,v])=>"<span><b>"+z[1]+" "+(ap||rough(v)?"約 ":"")+km(v[2],ap||rough(v))+"</b>"+esc(v[1])+(v[5]?"<small>("+esc(v[5])+")</small>":"")+"</span>").join("")+"</div>":"")+"</div>":""}})()
  +"<div class=sm2><b>500 公尺內</b> 超商 "+ct("conv")+" 家・全聯 "+ct("px")+" 家・公園 "+ct("park")+" 個"+(N.have.includes("ele")?"・學校 "+(ct("ele")+ct("jun")+ct("sen")+ct("uni"))+" 所":"")+"・捷運站 "+ct("mrt")+" 站</div>"
  +"<div class=nw><div class=rdw>"+radar(o,K)+"<div class=rt></div></div><div class=nl>"+G.map(g=>{{const L=o.n.map((v,i)=>[v,i]).filter(z=>g[1].includes(K[z[0][0]][0]));return L.length?"<h4>"+g[0]+"</h4>"+L.map(([v,i])=>"<div data-i="+i+"><i>"+K[v[0]][1]+"</i><span><small>"+K[v[0]][2]+"</small> "+esc(v[1])+(K[v[0]][0]=="park"&&v[5]?" <small>"+ha(v[5])+"</small>":(K[v[0]][0]=="mrc"||CV.some(z=>z[0]==K[v[0]][0]))&&v[5]?" <small>"+esc(v[5])+"</small>":"")+"</span><b"+(v[2]<=500?" class=n5":"")+">"+(ap?"約 "+km(v[2],1):mt(v[2]))+"</b>"+wk(v[2])+"</div>").join(""):""}}).join("")+"</div></div>"+(lack.length?"<div class=nt>⏳ "+lack.join("、")+"的資料還沒抓到,執行 House dashboard 後補上。</div>":"")+gm(o)
  +"<div class=nt>距離是<b>直線距離</b>,實際走路會更遠;走路時間用直線距離 × 1.3、每分鐘 80 公尺估算。每一類列出最近的,20 公里內沒有就不列;圖書館、運動、藝文類只列 2 公里內,運動場含運動公園。"+(ap?"":o.g[2]==3?"位置取自實價登錄的路口或門牌,可能差幾十到一百多公尺。":"位置取自備查的第一筆地號,大基地可能差幾十公尺。")+"<br>周邊設施 © OpenStreetMap 貢獻者"+(N.d?"("+N.d.replaceAll("-","/")+")":"")+",由志工維護,可能有漏或已歇業,看屋前請再確認。</div>";
  const li=[...nb.querySelectorAll(".nl [data-i]")],pt=[...nb.querySelectorAll(".rp")],rt=nb.querySelector(".rt"),hi=i=>{{li.concat(pt).forEach(z=>z.classList.toggle("s",z.dataset.i==i));const v=o.n[i];if(rt&&v)rt.textContent=K[v[0]][2]+" "+v[1]+" "+(ap?"約 "+km(v[2],1):mt(v[2]))}};li.concat(pt).forEach(z=>{{z.addEventListener("mouseover",()=>hi(z.dataset.i));z.addEventListener("click",()=>hi(z.dataset.i))}})}})}}
const km=(v,e)=>(e?Math.max(.1,v/1000).toFixed(1):v<995?(v/1000).toFixed(2):(v/1000).toFixed(1))+" 公里";
function n1k(o,N,k){{const z=N.k.findIndex(a=>a[0]==k),v=o&&o.n.find(a=>a[0]==z);return v&&v[2]<=1000?v:null}}
let NLAST=null;const ha=v=>v>=1e4?(v/1e4).toFixed(1)+" 公頃(約 "+Math.round(v/3.3058).toLocaleString()+" 坪)":Math.round(v).toLocaleString()+" 平方公尺(約 "+Math.round(v/3.3058).toLocaleString()+" 坪)",rough=v=>v&&/估的/.test(v[5]||"");
const CV=[["lib","📚","圖書館"],["spt","🏃","運動場"],["nsc","🏋️","國民運動中心"],["art","🎨","美術館"],["cul","🎭","文化中心"],["dom","🏟️","巨蛋"]],hasT=(o,N,f)=>f==1?n1k(o,N,"mrt")||n1k(o,N,"mrc"):f==2?n1k(o,N,"park"):n1k(o,N,CV[f-3][0]),CVF=CV.map((z,i)=>"<span data-f="+(i+3)+">"+z[1]+" "+z[2]+"</span>").join("");
function tags(x,N){{const o=N&&N.p[x[7]];if(!o)return "";NLAST=N;const t=(k,cl,e,nm)=>{{const a=n1k(o,N,k),q=o.g[2]==2||rough(a);return a?"<span class='tg1 "+cl+"' role=button data-u='"+esc(x[7])+"' data-k="+k+">"+e+" "+nm+" "+(q?"約 ":"")+km(a[2],q)+"</span>":""}};return t("mrt","m","🚇","捷運")+t("mrc","c","🚧","興建中捷運")+t("park","p","🌳","公園")+CV.map(z=>t(z[0],"v",z[1],z[2])).join("")}}
/* 標籤說明:滑鼠移上去或手指點一下,顯示站名、公園名稱和面積 */
function tipOf(el){{const N=NLAST,o=N&&N.p[el.dataset.u];if(!o)return "";const k=el.dataset.k,z=N.k.findIndex(a=>a[0]==k),L=o.n.filter(v=>v[0]==z&&v[2]<=1000),ap=o.g[2]==2,w=v=>"走路約 "+Math.max(1,Math.round(v*1.3/80))+" 分";
 return L.map(v=>"<div><b>"+(k=="park"?"🌳 ":k=="mrc"?"🚧 ":k=="mrt"?"🚇 ":CV.find(z=>z[0]==k)[1]+" ")+esc(v[1])+(k=="mrt"&&!/站$/.test(v[1])?"站":"")+"</b>"+(k=="park"?"<span>面積:"+(v[5]?ha(v[5]):N.v==2?"沒有資料":"執行更新後顯示")+"</span>":k=="mrc"?"<span>興建中・"+esc(v[5]||"")+"</span>":k=="mrt"?"<span>已通車</span>":"<span>"+CV.find(z=>z[0]==k)[2]+(v[5]?"・"+esc(v[5]):"")+"</span>")+"<span>直線 "+(ap||rough(v)?"約 ":"")+km(v[2],ap||rough(v))+"・"+w(v[2])+"</span></div>").join("")+(ap?"<i>建案位置用路名估的,距離只能當大概</i>":"")}}
run(function(){{let py=0;const b=document.createElement("div");b.id="tgp";b.hidden=true;document.body.appendChild(b);let cur=null;const hide=()=>{{b.hidden=true;if(cur)cur.classList.remove("on");cur=null}},show=el=>{{if(cur==el&&!b.hidden)return;hide();const h=tipOf(el);if(!h)return;cur=el;el.classList.add("on");b.innerHTML=h;b.hidden=false;const r=el.getBoundingClientRect(),v=window.visualViewport;py=r.top;const vw=v?v.width:innerWidth,vl=v?v.offsetLeft:0,bw=b.offsetWidth,bh=b.offsetHeight,vh=(v?v.offsetTop+v.height:innerHeight);b.style.left=Math.max(vl+6,Math.min(r.left,vl+vw-bw-6))+"px";b.style.top=(r.bottom+bh+10>vh&&r.top-bh-6>0?r.top-bh-6:r.bottom+6)+"px"}};
 let tt=0;document.addEventListener("touchstart",()=>tt=Date.now(),{{passive:true}});
 document.addEventListener("mouseover",e=>{{if(Date.now()-tt<900)return;const t=e.target.closest&&e.target.closest(".tg1[data-u]");if(t)show(t);else if(cur&&!e.target.closest("#tgp"))hide()}});
 document.addEventListener("click",e=>{{const t=e.target.closest&&e.target.closest(".tg1[data-u]");if(t){{e.stopPropagation();e.preventDefault();cur==t&&Date.now()-tt<900?hide():show(t)}}else if(!e.target.closest||!e.target.closest("#tgp"))hide()}},true);
 document.addEventListener("scroll",()=>{{if(cur&&Math.abs(cur.getBoundingClientRect().top-py)>4)hide()}},true)}});
function showPJ(c,d,y0){{if(!PS)return;const src=PS.pj[c]||{{}};let r=d?(src[d]||[]).map(x=>[...x,d]):Object.keys(src).flatMap(k=>src[k].map(x=>[...x,k]));r.sort((a,b)=>b[2]-a[2]||b[3]-a[3]);const all=r.length,key=d?c+"|"+d:c,R0=r;r=r.slice(0,100);
 let h="<h3>🏗 "+esc(c+(d||""))+" 預售建案</h3>";
 if(PS.pie[key])h+="<b style='font-size:14px'>建商推案佔比(依戶數)</b> <div class=md id=pmy><span data-y=0>近一年</span><span data-y=1 class=on>2021 年 7 月至今</span></div>"+gseg("pmg")+"<div class=hint>👉 點「戶・案」或公司名稱,看有哪些建案和位置</div><div id=pmp data-bk='"+esc(key)+"'>"+pieH(key,1)+"</div>";
 h+=all?"<b style='font-size:14px'>近一年有成交的建案 "+all+" 個</b> <span class=hint>👉 點案名看地圖和周邊;點標籤看站名、館名、公園面積</span>"+(all>100?"<small>(列出成交最多的 100 個)</small>":"")+"<div class=md id=pjf hidden><span data-f=0 class=on>全部</span><span data-f=1>🚇 1 公里內有捷運(含興建中)</span><span data-f=2>🌳 1 公里內有公園</span>"+CVF+"</div><div id=pjl></div>"+"<div class=nt>單價、總價是近一年成交的中位數,含車位。成交看實價登錄,已解約的不算;總戶數是建商申報備查的戶數。按表頭可排序。案名裡的「□」是政府原始檔就缺的字,查得到的已經補上。</div>":(Object.keys(PS.pj).length<20&&!PS.pj[c]?"<div class=nt style='background:#fff4e5;border-color:#ef7d00;font-size:14px'><b>⏳ "+esc(c)+"的案名、建商和價格還沒抓到</b><br>執行 House dashboard 後,這裡就會列出建案名單和建商圓餅圖。</div>":"<div class=nt>近一年沒有預售成交。</div>");
 const m=document.getElementById("pm");if(pmTall()){{m.style.alignItems="flex-start";m.style.paddingTop=Math.max(12,(y0||200)-160)+"px";m.firstChild.style.maxHeight="none"}}document.getElementById("pmc").innerHTML=h;m.hidden=false;pmFit();m.firstChild.scrollTop=0;if(!pmTall())document.body.style.overflow="hidden";const pl=document.getElementById("pjl");let NN=null;const dl=f=>{{r=(f==1?R0.filter(x=>NN.p[x[7]]&&hasT(NN.p[x[7]],NN,1)):f?R0.filter(x=>NN.p[x[7]]&&hasT(NN.p[x[7]],NN,f)):R0).slice(0,100);
  pl.innerHTML=(f?"<div class=hint>符合 "+r.length+(r.length==100?" 個以上":" 個")+"</div>":"")+(r.length?"<div class=w><table class=st id=pjt><tr><th>案名</th><th>建商</th>"+(d?"":"<th>區</th>")+"<th>"+PS.lq+" 成交</th><th>近一年成交</th><th>單價(萬/坪)</th><th>總價(萬)</th><th>總戶數</th></tr>"+r.map((x,i)=>"<tr><td class=pn data-i="+i+"><u>"+esc(x[0])+"</u>"+tags(x,NN)+"</td><td>"+(x[1]<0?"<small style='color:#999'>"+(PS.pie[c]?"查不到":"待抓取")+"</small>":esc(PS.B[x[1]])+gnm(x[1]))+"</td>"+(d?"":"<td>"+esc(x[8])+"</td>")+nm(x[2])+nm(x[3])+nm(x[4],1)+nm(x[5])+nm(x[6])+"</tr>").join("")+"</table></div>":"<div class=nt>沒有符合的建案</div>");
  const t=document.getElementById("pjt");if(t){{sortable(t);t.querySelectorAll("td.pn").forEach(z=>z.onclick=()=>showSite(c,d,r[+z.dataset.i],y0))}}}};
 if(pl){{dl(0);near().then(N=>{{if(!N||!pl.isConnected||!R0.some(x=>N.p[x[7]]))return;NN=N;dl(0);const f=document.getElementById("pjf");f.hidden=false;seg(f,b=>dl(+b.dataset.f))}})}}const y=document.getElementById("pmy");let yy=1;const dp=()=>document.getElementById("pmp").innerHTML=pieH(key,yy);if(y){{seg(y,b=>{{yy=+b.dataset.y;dp()}});seg(document.getElementById("pmg"),b=>{{PG=+b.dataset.g;dp();gsync()}})}}document.getElementById("pmx").focus()}}
/* 只有「被放在整頁長的框架裡」(例如 App 預覽)才不限高;一般瀏覽器(含手機的電腦版網站模式)一律限制在看得到的範圍內捲動 */
function pmTall(){{let f=false;try{{f=window.self!==window.top}}catch(e){{f=true}}return f&&innerHeight>screen.height*1.6}}
function pmFit(){{const m=document.getElementById("pm"),v=window.visualViewport;if(m.hidden||!v||pmTall())return;m.style.inset="auto";m.style.left=v.offsetLeft+"px";m.style.top=v.offsetTop+"px";m.style.width=v.width+"px";m.style.height=v.height+"px";m.style.boxSizing="border-box";m.firstChild.style.maxHeight=(v.height-24)+"px"}}
if(window.visualViewport)["resize","scroll"].forEach(t=>visualViewport.addEventListener(t,pmFit));
run(function(){{const m=document.getElementById("pm"),shut=()=>{{m.hidden=true;document.body.style.overflow=""}};document.getElementById("pmx").onclick=shut;m.addEventListener("click",e=>{{if(e.target==m)shut()}});document.addEventListener("keydown",e=>{{if(e.key=="Escape"&&!m.hidden)shut()}});
 if(!PS){{["psc","tpc","bdc"].forEach(i=>document.getElementById(i).hidden=true);return}}
 const miss=Object.keys(PS.p).filter(k=>!PS.p[k].some(x=>x!=null)),hp=!miss.length,off=new Set(["新北市","臺南市"]);let M=hp?"p":"n";const all=Object.keys(PS.n),sh=PS.q.indexOf("2021Q3"),dr=()=>{{const S={{}};all.filter(k=>!off.has(k)).forEach(k=>S[k]=PS[M][k]);const w=document.getElementById("psw");w.hidden=!(M=="p"&&miss.length);w.innerHTML="<b>⏳ "+miss.join("、")+"的預售單價還沒抓到</b>,所以圖上沒有線。執行 House dashboard 後就會補上。";if(M=="p")miss.forEach(k=>delete S[k]);lines("pss","psr",PS.q,S,COL,M=="p"?f1:x=>f0(x)+" 筆",M=="p",sh)}};
 all.forEach(k=>{{const s=document.createElement("span");s.textContent=k;s.style.borderColor=s.style.color=COL[k];s.className=off.has(k)?"off":"";s.onclick=()=>{{off.has(k)?off.delete(k):off.add(k);s.className=off.has(k)?"off":"";dr()}};document.getElementById("pch").appendChild(s)}});
 const pmd=document.getElementById("pmd");[...pmd.children].forEach(b=>b.classList.toggle("on",b.dataset.m==M));seg(pmd,b=>{{M=b.dataset.m;dr()}});dr();
 const ct=Object.keys(PS.top),anyh=ct.some(c=>PS.top[c].h);document.getElementById("tpn").textContent=anyh?"近一年("+PS.yr.replaceAll("-","/")+" ~ "+PS.last.replaceAll("-","/")+")備查戶數排名。點區名看建案和建商":"建案備查資料還沒抓,先用近一年預售成交筆數排名。點區名看建案";
 document.getElementById("tpt").innerHTML="<tr><th>縣市</th><th>名次</th><th>區</th>"+(anyh?"<th>推案戶數</th><th>案數</th>":"")+"<th>佔全市</th><th>近一年成交</th><th>單價(萬/坪)</th></tr>"+ct.map(c=>PS.top[c].r.map((r,i)=>"<tr>"+(i?"<td></td>":"<td><b style='color:"+COL[c]+"'>"+c+"</b></td>")+"<td>"+["🥇","🥈","🥉"][i]+"</td><td class=pc data-c="+c+" data-d='"+esc(r[0])+"'>"+esc(r[0])+"</td>"+(anyh?nm(r[1])+nm(r[2]):"")+"<td>"+(((PS.top[c].h?r[1]:r[3])/PS.top[c].s)*100).toFixed(0)+"%</td>"+nm(r[3])+nm(r[4],1)+"</tr>").join("")).join("");
 let tc="臺中市",tm=anyh?5:6;const tpm=document.getElementById("tpm"),td=()=>{{const S={{}},cc={{}};PS.top[tc].r.forEach((r,i)=>{{S[r[0]]=r[tm]||[];cc[r[0]]=["#5a32a3","#e67e22","#16a085"][i]}});lines("tps","tpr",PS.tq,S,cc,tm==7?f1:x=>f0(x)+(tm==5?" 戶":" 筆"),tm==7,-1)}};
 [...tpm.children].forEach(b=>b.classList.toggle("on",+b.dataset.m==tm));seg(tpm,b=>{{tm=+b.dataset.m;td()}});pick(document.getElementById("tpch"),ct,tc,c=>{{tc=c;td()}});td();
 run(function(){{const t=PS.t10,o=document.getElementById("t10g"),sm=document.getElementById("t10s");if(!t.r.length){{sm.textContent="建商資料要等 House dashboard 執行後才會出現";return}}
  sm.textContent=(t.f?"":"目前只抓到 "+t.s+"・")+"第 1 名 "+PS.B[t.r[0][0]]+" "+t.r[0][1].toLocaleString()+" 戶";const mx=Math.max(...t.r.flatMap(r=>r[3])),n=t.y.length,w=150/n;
  o.innerHTML=t.r.map((r,i)=>"<div><b>"+(i+1)+". "+esc(PS.B[r[0]])+"</b><small class=tt data-b='共 "+r[1].toLocaleString()+" 戶・"+r[2]+" 案'>共 "+r[1].toLocaleString()+" 戶・"+r[2]+" 案</small><svg viewBox='0 0 150 92' role=img aria-label='歷年推案戶數'>"+r[3].map((v,j)=>{{const h=v/mx*58,x=j*w;return "<rect x="+(x+w*.14).toFixed(1)+" y="+(76-h).toFixed(1)+" width="+(w*.72).toFixed(1)+" height="+Math.max(h,.6).toFixed(1)+" rx=1.5 fill='"+(j==0||j==n-1?"#b9a6e3":"#5a32a3")+"'></rect><text x="+(x+w/2).toFixed(1)+" y="+(73-h).toFixed(1)+" text-anchor=middle font-size=8 fill=#444>"+(v?(v>=10000?(v/1000).toFixed(0)+"k":v):"")+"</text><text x="+(x+w/2).toFixed(1)+" y=88 text-anchor=middle font-size=9 fill=#888>"+String(t.y[j]).slice(2)+"</text><rect class=hb x="+x.toFixed(1)+" y=0 width="+w.toFixed(1)+" height=92 data-t='"+t.y[j]+(j==0?" 下半年 ":j==n-1?" 至今 ":" 年 ")+v.toLocaleString()+" 戶"+(r[1]?"(佔 "+(v/r[1]*100).toFixed(0)+"%)":"")+"' />"}}).join("")+"<line x1=0 x2=150 y1=76 y2=76 stroke=#ccc /></svg></div>").join("")}});
 const ks=["全國","六都",...ct,...Object.keys(PS.pie).filter(k=>!k.includes("|")&&k!="全國"&&k!="六都"&&!ct.includes(k))].filter(k=>PS.pie[k]),bp=document.getElementById("bdp");let bk=ks[0],by=0;const bd=()=>bp.innerHTML=pieH(bk,by);if(ks.length)pick(document.getElementById("bdch"),ks,bk,k=>{{bk=k;bd()}});const bm=document.getElementById("bdm");bm.firstChild.className="on";seg(bm,b=>{{by=+b.dataset.y;bd()}});seg(document.getElementById("bdg"),b=>{{PG=+b.dataset.g;bd()}});gsync=()=>{{document.querySelectorAll("#bdg span").forEach(x=>x.classList.toggle("on",+x.dataset.g==PG));bd()}};bd();
 const hs=[...document.querySelectorAll("#ct th")],pi=hs.findIndex(h=>h.textContent.startsWith("預售筆數"));if(pi>0)document.querySelectorAll("#ct tr").forEach((tr,i)=>{{if(i&&+tr.children[pi].dataset.v>0){{tr.children[pi].classList.add("pc");tr.children[pi].dataset.c=tr.children[0].dataset.n}}}});
 document.addEventListener("click",e=>{{const t=e.target.closest("td.pc");if(t)showPJ(t.dataset.c,t.dataset.d,e.clientY)}})}});
run(function(){{let cur=null;function off(){{if(!cur)return;const p=cur;cur=null;if(!p.isConnected)return;p.classList.remove("h");p.querySelectorAll(".s").forEach(x=>x.classList.remove("s"));const t=p.classList.contains("pie")?p.previousElementSibling:p.querySelector(".tt");if(t)t.textContent=t.dataset.b}}
 function on(e){{const x=e.target.closest&&e.target.closest(".pie [data-i],.hb");if(!x)return off();const p=x.closest(".pie")||x.closest(".tg>div");if(cur&&cur!=p)off();cur=p;p.querySelectorAll(".s").forEach(z=>z.classList.remove("s"));
  if(p.classList.contains("pie")){{p.classList.add("h");p.querySelectorAll("[data-i='"+x.dataset.i+"']").forEach(z=>z.classList.add("s"));p.previousElementSibling.innerHTML=p.querySelector(".pl [data-i='"+x.dataset.i+"']").dataset.t}}
  else{{x.classList.add("s");const t=p.querySelector(".tt");t.classList.add("s");t.textContent=x.dataset.t}}}}
 let lt=0;document.addEventListener("mouseover",e=>{{if(Date.now()-lt>800)on(e)}});document.addEventListener("touchstart",e=>{{lt=Date.now();on(e)}},{{passive:true}});document.addEventListener("touchend",()=>lt=Date.now(),{{passive:true}});document.addEventListener("touchmove",e=>{{const t=e.touches[0],x=document.elementFromPoint(t.clientX,t.clientY);if(x&&cur)on({{target:x}})}},{{passive:true}})}});
function closeDP(){{document.getElementById("dp").innerHTML="";document.querySelectorAll("#ct tr.sel").forEach(x=>x.classList.remove("sel"))}}
function showDist(c,tr){{const dp=document.getElementById("dp");document.querySelectorAll("#ct tr.sel").forEach(x=>x.classList.remove("sel"));
 const rows=(D.dist||{{}})[c];
 if(!rows||!rows.length){{dp.innerHTML="<div class=box><span class=x onclick=closeDP()>✕</span><h4>"+esc(c)+"</h4><div class=nt style='margin:0'>各鄉鎮市區資料要等自動抓取內政部實價登錄後才會出現(第一次執行 House dashboard 之後)。</div></div>";return}}
 tr.classList.add("sel");
 let h="<div class=box><span class=x onclick=closeDP()>✕ 收起</span><h4>"+esc(c)+" 各鄉鎮市區・"+esc(D.dq)+"(實價登錄)</h4><div class=w><table class=st id=dt><tr><th>鄉鎮市區</th><th>價格狀態</th><th>成屋筆數</th><th>季增</th><th>年增</th><th>單價中位(萬/坪)</th><th>單價年增</th><th>預售筆數</th><th>預售年增</th></tr>";const ts={{}};((D.st.t||{{}})[c]||[]).forEach(x=>ts[x[0]]=x);const sv={{g:3,o:2,n:1,r:0}},sc=t=>{{const x=ts[t];return x?"<td data-v="+sv[x[1]]+"><span class='sc "+x[1]+"'>"+x[2]+"</span><br><small>"+esc(x[3])+"</small></td>":"<td data-v=-1><small style='color:#999'>成交太少</small></td>"}};
 rows.forEach(r=>{{h+="<tr><td>"+esc(r[0])+"</td>"+sc(r[0])+nm(r[1])+pc(r[2])+pc(r[3])+nm(r[4],1)+pc(r[5])+(r[6]>0?nm(r[6]).replace("<td ","<td class=pc data-c="+c+" data-d='"+esc(r[0])+"' "):nm(r[6]))+pc(r[7])+"</tr>"}});
 h+="</table></div><div class=nt>住宅用途、有建物的買賣才算;單價為實價登錄「每平方公尺單價」換算成每坪,含車位攤算。筆數少的區(例如一季不到 10 筆)單價容易跳動,看趨勢就好。價格狀態用屋齡 3 年以上中古屋的兩季平均年增判斷,所以和單季的單價年增會不同。按表頭可排序。</div></div>";
 dp.innerHTML=h;sortable(document.getElementById("dt"));dp.scrollIntoView({{behavior:"smooth",block:"nearest"}})}}
/* 關鍵字搜尋:空白分開的字要同時符合,例如「北屯 寶佳」 */
run(function(){{const q=document.getElementById("q"),o=document.getElementById("qr"),qx=document.getElementById("qx");if(!q)return;
 const VR={{"台":"臺","悦":"悅","滙":"匯","藴":"蘊","寳":"寶","双":"雙","峯":"峰"}},nz=t=>String(t||"").toLowerCase().replace(/[台悦滙藴寳双峯]/g,z=>VR[z]).replace(/[□\\s·．・‧]/g,"");
 const trs=[...document.querySelectorAll("#ct tr")].slice(1);let IX=null,ld=null,tm=0,last=[];
 const build=C=>{{const P=[],bc={{}},seen=new Set();Object.keys(C||{{}}).forEach(c=>C[c].forEach(r=>{{const b=PS.B[r[2]],g=PS.g[r[2]],gn=g==null?"":PS.B[g];P.push({{c:c,r:r,n:nz(r[0]),h:nz(r[0]+"|"+c+r[1]+"|"+b+"|"+gn+"|"+(r[6]||""))}});seen.add(r[5]);[r[2],g].forEach(z=>{{if(z!=null){{const w=bc[z]=bc[z]||[0,0];w[0]++;w[1]+=r[3]||0}}}})}}));
  Object.keys(PS.pj).forEach(c=>Object.keys(PS.pj[c]).forEach(d=>PS.pj[c][d].forEach(x=>{{if(!x[7]||!seen.has(x[7]))P.push({{c:c,x:[...x,d],n:nz(x[0]),h:nz(x[0]+"|"+c+d)}})}})));
  return {{P:P,B:Object.keys(bc).map(z=>({{b:+z,n:nz(PS.B[z]),k:bc[z]}})).sort((a,b)=>b.k[1]-a.k[1]),S:null}}}};
 const SI=i=>i<3?["🚇 ","🚧 ","🌳 "][i]:CV[i-3][1]+" ";const stn=N=>{{const m={{}};if(!N)return [];const ks=["mrt","mrc","park",...CV.map(z=>z[0])].map(k=>N.k.findIndex(a=>a[0]==k));Object.keys(N.p).forEach(u=>N.p[u].n.forEach(v=>{{const i=ks.indexOf(v[0]);if(i<0||v[2]>1000)return;const key=i+"|"+v[1]+"|"+v[3].toFixed(2)+"|"+v[4].toFixed(2),w=m[key]=m[key]||{{i:i,t:v[1],a:v[5],la:v[3],lo:v[4],n:nz(v[1]),u:0}};w.u++}}));return Object.values(m).sort((a,b)=>b.u-a.u)}};
 const load=()=>ld||(ld=(PS?cases():Promise.resolve(null)).then(C=>{{IX=PS?build(C):{{P:[],B:[]}};return PS?near():null}}).then(N=>{{IX.S=stn(N);go()}}).catch(()=>{{}}));
 const mk=(x,c)=>{{const y=((PS.pj[c]||{{}})[x[1]]||[]).find(z=>z[7]&&z[7]==x[5]),v=(y||[x[0],x[2],0,0,null,null,x[3],x[5]]).slice(0,8);v[8]=x[1];v.ad=x[6];v.dt=x[4];return v}};
 const act=(m,y)=>{{const shut=()=>document.getElementById("pmx").click();
  if(m.t=="c"){{const tr=trs.find(t=>t.children[0].dataset.n==m.c);if(tr)showDist(m.c,tr)}}
  else if(m.t=="d")showPJ(m.c,m.d,y);
  else if(m.t=="b")showCo("全國",m.b,1,y,null);
  else if(m.t=="p"){{const e=m.e,x=e.x||mk(e.r,e.c);openPM("",y);showSite(e.c,x[8],x,y,shut)}}
  else if(m.t=="all")showCo("全國",-1,1,y,null,{{t:"🔍 "+q.value.trim(),u:new Set(m.L.filter(e=>e.r).map(e=>e.r[5]))}});
  else if(m.t=="s"){{const w=m.w,cs=new Set();near().then(N=>{{const hit=()=>Object.keys(N.p).filter(u=>N.p[u].n.some(v=>v[2]<=1000&&v[1]==w.t&&Math.abs(v[3]-w.la)<.006&&Math.abs(v[4]-w.lo)<.006));const h=new Set(hit());IX.P.forEach(e=>{{if(e.r&&h.has(e.r[5]))cs.add(e.c)}});Promise.all([...cs].map(nearC)).then(()=>showCo("全國",-1,1,y,null,{{t:SI(w.i)+w.t+(w.i==0&&!/站$/.test(w.t)?"站":"")+" 1 公里內的建案",n:(w.i==2?(w.a?"面積 "+ha(w.a)+"。":"")+"列出離這座公園最近的建案":w.i>2?(w.a?w.a+"。":"")+"列出離這裡 1 公里內的建案":(w.i==1&&w.a?w.a+"。":"")+"列出以這一站為最近車站的建案"),u:new Set(hit())}}))}})}}}};
 const go=()=>{{const raw=q.value.trim(),T=raw.split(/\\s+/).map(nz).filter(z=>z);qx.hidden=!raw;if(!T.length){{o.hidden=true;o.innerHTML="";return}}
  const all=t=>T.every(z=>t.includes(z)),one=T.length==1,J=[],A=[];const add=(m,h)=>{{A.push(m);return "<button type=button data-i="+(A.length-1)+">"+h+"</button>"}},sec=(t,L)=>{{if(L.length)J.push("<div class=qs><b>"+t+"</b>"+L.join("")+"</div>")}};
  const pl=[];trs.forEach(t=>{{const c=t.children[0].dataset.n;if(all(nz(c)))pl.push(add({{t:"c",c:c}},"🗺 "+esc(c)+"<small>各鄉鎮市區</small>"))}});
  Object.keys(D.dist||{{}}).forEach(c=>(D.dist[c]||[]).forEach(r=>{{if(all(nz(c+r[0]))&&!all(nz(c))&&pl.length<12)pl.push(add({{t:"d",c:c,d:r[0]}},"📍 "+esc(c+r[0])+"<small>預售建案</small>"))}}));sec("縣市・行政區",pl);
  if(IX){{sec("建商・集團",IX.B.filter(b=>all(b.n)).slice(0,6).map(b=>add({{t:"b",b:b.b}},"🏢 "+esc(PS.B[b.b])+"<small>"+b.k[0]+" 案・"+b.k[1].toLocaleString()+" 戶</small>")));
   if(IX.S)sec("捷運站・公園・運動藝文",IX.S.filter(w=>all(w.n)||(w.i<2&&all(w.n+nz("捷運站")))&&T.some(z=>w.n.includes(z))).slice(0,10).map(w=>add({{t:"s",w:w}},SI(w.i)+esc(w.t)+"<small>"+(w.i==1?"興建中・":"")+"1 公里內 "+w.u+" 案以上</small>")));
   const L=IX.P.filter(e=>all(e.h)).map(e=>[(one?(e.n==T[0]?0:e.n.startsWith(T[0])?1:e.n.includes(T[0])?2:3):T.some(z=>e.n.includes(z))?1:2),e]).sort((a,b)=>a[0]-b[0]||((b[1].r||[])[4]||"").localeCompare((a[1].r||[])[4]||"")).map(z=>z[1]);
   const pr=L.slice(0,12).map(e=>add({{t:"p",e:e}},"🏗 "+esc(e.r?e.r[0]:e.x[0])+"<small>"+esc(e.c+(e.r?e.r[1]:e.x[8]))+(e.r?"・"+esc(PS.B[e.r[2]]):"")+"</small>"));if(L.length>12)pr.push(add({{t:"all",L:L}},"<u>看全部 "+L.length.toLocaleString()+" 案 ›</u>"));sec("建案",pr)}}
  last=A;o.innerHTML=J.join("")||(IX&&IX.S?"<div class=hint>找不到「"+esc(raw)+"」。可以少打幾個字,或用空白分開,例如「北屯 寶佳」。</div>":"<div class=hint>讀取資料中…</div>");if(J.length&&!(IX&&IX.S))o.innerHTML+="<div class=hint>建案資料讀取中…</div>";o.hidden=false}};
 q.addEventListener("focus",load);q.addEventListener("input",()=>{{load();clearTimeout(tm);tm=setTimeout(go,150)}});q.addEventListener("keydown",e=>{{if(e.key=="Enter"&&!e.isComposing){{const b=o.querySelector("button");if(b)b.click()}}else if(e.key=="Escape"){{q.value="";go()}}}});
 qx.onclick=()=>{{q.value="";go();q.focus()}};o.addEventListener("click",e=>{{const b=e.target.closest("button");if(b)act(last[+b.dataset.i],e.clientY)}})}});
document.querySelectorAll("#ct tr").forEach((tr,i)=>{{if(!i)return;const td=tr.children[0];td.onclick=()=>showDist(td.dataset.n,tr)}});
document.querySelectorAll("[data-go]").forEach(b=>{{b.setAttribute("role","button");b.tabIndex=0;const go=()=>{{const t=document.getElementById(b.dataset.go);if(!t)return;t.scrollIntoView({{behavior:"smooth",block:"start"}});t.classList.remove("fl");void t.offsetWidth;t.classList.add("fl")}};
 b.addEventListener("click",e=>{{if(!e.target.closest("a"))go()}});b.addEventListener("keydown",e=>{{if(e.target===b&&(e.key=="Enter"||e.key==" ")){{e.preventDefault();go()}}}})}});
run(()=>document.querySelectorAll("table.st").forEach(sortable));
document.addEventListener("click",e=>{{const td=e.target.closest("td");if(!td)return;const tr=td.parentNode,tb=tr.closest("table"),keep=tb.id=="ct"&&td===tr.children[0],was=tr.classList.contains("pk");
 tb.querySelectorAll("tr.pk").forEach(x=>x.classList.remove("pk"));if(!was||keep)tr.classList.add("pk")}});
document.querySelectorAll("a[href='#rbt'],a[href='#bkt'],a[href='#pbt']").forEach(a=>a.addEventListener("click",()=>{{document.getElementById(a.getAttribute("href").slice(1)).open=true}}));
</script></body></html>"""
    os.makedirs(os.path.dirname(out), exist_ok=True)
    open(out, "w", encoding="utf-8").write(page)
    idx = os.path.join(os.path.dirname(out), "index.html")          # 網址只打到資料夾時自動轉到 house.html
    if not os.path.exists(idx):
        open(idx, "w").write('<meta http-equiv="refresh" content="0; url=house.html">')
    say(f"  [house] 寫出 {out}")


def _sync():
    """GitHub 上執行時:先換成倉庫最新的一版再跑。排隊中的執行拿到的是按下當時的舊版,直接存檔會和別次的結果混在一起"""
    if not os.environ.get("GITHUB_ACTIONS") or os.environ.get("HOUSE_SYNCED"):
        return
    g = lambda *a: subprocess.run(["git", *a], capture_output=True, text=True)
    try:
        br = os.environ.get("GITHUB_REF_NAME") or "main"
        a = g("rev-parse", "HEAD").stdout.strip()
        if g("fetch", "--depth=1", "origin", br).returncode or g("reset", "--hard", "FETCH_HEAD").returncode:
            say("  [house] 同步最新版失敗,用目前的版本繼續")
            return
        b = g("rev-parse", "HEAD").stdout.strip()
    except Exception as e:
        say(f"  [house] 同步最新版失敗: {e!r}")
        return
    os.environ["HOUSE_SYNCED"] = "1"
    if a != b:
        print(f"  [house] 倉庫有更新({a[:7]} → {b[:7]}),改用最新版重新開始", flush=True)
        os.execv(sys.executable, [sys.executable, "-u", *sys.argv])


def _no_merge():
    """docs、data 都是程式產生的整份檔案,禁止 git 逐行合併(會把兩個版本混成一份壞掉的網頁)"""
    for d in ("docs", D):
        os.makedirs(d, exist_ok=True)
        open(os.path.join(d, ".gitattributes"), "w").write("* -merge\n")


NTOP = ("<!--ntc--><div style='max-width:960px;box-sizing:border-box;margin:0 auto 12px;background:#fff8e1;border:2px solid #e0a800;border-radius:12px;padding:9px 14px;font-size:14px;line-height:1.6;color:#4a3b00'>"
        "⚠️ <b>個人研究紀錄,不是投資或購屋建議。</b>頁面中的燈號、買賣條件和回測都是歷史統計,不代表未來,也不是叫任何人買賣。<a href='#ntc'>看完整聲明</a></div><!--/ntc-->")
NBOT = ("<!--ntc--><div id=ntc style='max-width:960px;box-sizing:border-box;margin:16px auto;background:#f7f7f5;border:1px solid #d8d8d2;border-radius:12px;padding:10px 14px;font-size:13px;line-height:1.7;color:#444'>"
        "<b style='font-size:14.5px'>📋 網站使用及資料聲明</b><ol style='margin:6px 0 8px;padding-left:20px'>"
        "<li>本網站為站長個人的房市與營建股研究紀錄,內容僅供研究參考,不構成任何購屋、投資、交易或不動產仲介建議,也不推薦買賣任何股票。本網站不提供證券投資顧問服務,不收費、不代客操作。</li>"
        "<li><b>燈號與買賣條件:</b>「亮燈」「買進」「賣出」「分批」「停損」等文字,是把固定條件套用到歷史資料的研究結果,由程式自動產生,不考慮任何人的資金、年齡和風險承受度,不是對特定人或不特定人的買賣建議。</li>"
        "<li><b>回測:</b>勝率、賺賠比、平均報酬只反映過去特定期間和計算條件,部分筆數很少,且只含目前仍在交易的股票,結果可能偏樂觀。實際買賣還有滑價、流動性和稅費差異,過去績效不保證未來報酬,投資可能損失本金。</li>"
        "<li><b>股價與估值:</b>股價、K 線、本益比、殖利率為收盤後整理,不是即時報價,可能延遲、缺漏或因除權息調整而不同,請以證券交易所、櫃買中心和公開資訊觀測站為準。</li>"
        "<li><b>完工與獲利估算:</b>完工時程、總銷、淨利及 EPS 換算為估算值,不是公司公布的財務預測。工程延後、銷售率、分回比例和交屋時間都會讓結果不同。「誰準、誰常延」是依公開說法前後比對,不是對公司信用或品質的評價。</li>"
        "<li>資料來自政府公開資訊、公司公告、媒體報導及其他公開統計來源,並經自行整理和計算。更新時間、統計口徑和完整性可能不同,以原始資料單位公告為準。建商集團歸類是市場整理,不是官方名單。</li>"
        "<li>自行製作之圖表、分析文字及版面編排依法受著作權保護,未經同意請勿大量重製、散布或作為商業用途。政府開放資料、OpenStreetMap 及其他第三方資料不在此限,依其原授權條款利用。</li>"
        "<li>第三方資料、商標及著作之權利仍歸原權利人所有。引用及展示不代表與資料提供者、建商或相關企業有合作或背書關係。站長可能持有頁面中提到的股票。</li>"
        "<li>使用者應自行判斷並承擔風險。內容有誤或涉及權利爭議,請到 <a href='https://github.com/yopoyuan-star/Housing-/issues' target=_blank rel=noopener>這裡留言通知</a>,將儘速查核並處理。</li></ol>"
        "<b>📚 資料來源與授權</b><br>"
        "・政府資料:內政部(實價登錄、住宅價格指數、預售屋備查、統計月報)、各縣市政府(使用執照)、中央銀行。屬政府開放資料者,依<a href='https://data.gov.tw/license' target=_blank rel=noopener>政府資料開放授權條款</a>利用。<br>"
        "・周邊設施和車站位置:<a href='https://www.openstreetmap.org/copyright' target=_blank rel=noopener>© OpenStreetMap 貢獻者</a>,依 ODbL 授權;整理後的周邊設施資料檔(near 開頭)同樣以 ODbL 提供。<br>"
        "・股價、除權息:臺灣證券交易所、櫃買中心。公司財務、完工時程:公開資訊觀測站、各公司法說會和媒體報導。<br>"
        "・其他數據:信義房價指數、國泰房地產指數、591 新建案、房仲全聯會。新聞只列標題、來源和連結,內容權利屬原媒體。</div><!--/ntc-->")


def _notice():
    """兩個網頁最上面放一行提醒、最下面放完整聲明(重跑會先拿掉舊的再放)。公開版 tw-house 有自己的聲明,會把 ntc 標記中間的拿掉"""
    for f in ("docs/house.html", "docs/pipeline.html"):
        try:
            h = re.sub(r"<!--ntc-->.*?<!--/ntc-->", "", open(f, encoding="utf-8").read(), flags=re.S)
            k = h.rindex("<script")
            h = (h[:k] + NBOT + h[k:]).replace("<body>", "<body>" + NTOP, 1)
            open(f, "w", encoding="utf-8").write(h)
        except Exception as e:
            say(f"  [house] {f} 聲明沒放上: {e!r}")


VER_JS = """<!--ntc--><script>(function(){var V='__PV__',last=0,no='';function ck(){if(document.hidden||Date.now()-last<60000)return;last=Date.now();fetch('ver.txt?t='+Date.now(),{cache:'no-store'}).then(function(r){return r.ok?r.text():''}).then(function(t){t=t.trim();if(!/^\\d{14}$/.test(t)||t<=V||t===no||document.getElementById('pvbar'))return;
var d=document.createElement('div');d.id='pvbar';d.style.cssText='position:fixed;left:50%;bottom:18px;transform:translateX(-50%);z-index:2147483000;background:#1a5fb4;color:#fff;border-radius:999px;padding:9px 8px 9px 18px;font-size:15px;font-weight:800;box-shadow:0 4px 16px rgba(0,0,0,.35);cursor:pointer;white-space:nowrap;display:flex;align-items:center;gap:10px';
d.innerHTML="<span>🔄 有新資料,點我更新</span><span title='先不要' style='padding:0 10px;border-left:1px solid rgba(255,255,255,.4)'>✕</span>";
d.onclick=function(e){if(e.target===d.lastChild){no=t;d.remove();return}location.replace(location.pathname+'?v='+t)};document.body.appendChild(d)}).catch(function(){})}
document.addEventListener('visibilitychange',ck);window.addEventListener('pageshow',ck);window.addEventListener('focus',ck);setInterval(ck,600000)})();</script><!--/ntc-->"""


def _ver():
    """🔄 有新資料提醒:兩個網頁記住自己的版本,開著沒關的分頁回到畫面時比對 docs/ver.txt。內容真的有變才換版本
    (只差更新時間不算,免得白白提醒);包在 ntc 標記裡,公開版 tw-house 會自動拿掉"""
    import glob
    import hashlib
    try:
        fs = ("docs/house.html", "docs/pipeline.html")
        P = {f: re.sub(r"<!--ntc-->.*?<!--/ntc-->", "", open(f, encoding="utf-8").read(), flags=re.S) for f in fs}
        h = hashlib.md5()
        for f in fs:
            h.update(re.sub(r"20\d\d/\d\d/\d\d \d\d:\d\d|網頁產生 [\d/]+", "", P[f]).encode())
        for f in sorted(glob.glob("docs/*.json")):
            h.update(open(f, "rb").read())
        k, vf, hf = h.hexdigest(), "docs/ver.txt", os.path.join(D, "ver_hash.txt")
        old = [open(f).read().strip() if os.path.exists(f) else "" for f in (vf, hf)]
        v = old[0] if old[1] == k and re.fullmatch(r"\d{14}", old[0]) else datetime.now(TW).strftime("%Y%m%d%H%M%S")
        for f in fs:
            t = open(f, encoding="utf-8").read()
            i = t.rindex("</body>") if "</body>" in t else len(t)
            open(f, "w", encoding="utf-8").write(t[:i] + VER_JS.replace("__PV__", v) + t[i:])
        open(vf, "w").write(v)
        open(hf, "w").write(k)
        say(f"  [house] 網頁版本 {v}" + ("(內容沒變)" if v == old[0] else ""))
    except Exception as e:
        say(f"  [house] 新資料提醒沒放上: {e!r}")


if __name__ == "__main__":
    _sync()
    _no_merge()
    if "--px" in sys.argv:                                       # 只更新營建股股價(6/6 網站的日線)和 6/6 狀態,重畫網頁;每天 3 次,不重抓內政部資料
        import pipe
        pipe.fetch_stk(sys.modules[__name__])
    elif "--render" not in sys.argv:
        fetch()
    render()
    _notice()
    _ver()
