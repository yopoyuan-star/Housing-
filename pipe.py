"""即將完工建案資料庫 → docs/pipeline.html(由 housing.py 呼叫)
pipeline.csv       人工整理的法說會時程(放在倉庫最外層,每季更新)
data/house_lic.json 台中、桃園、高雄、新竹市使用執照,用地號比對預售備查建案(自動抓)
"""
import csv, gzip, io, json, os, re, ssl, statistics, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta

TW = timezone(timedelta(hours=8))
P = os.path.join("data", "house_lic.json")
HOST = {"臺中市": "https://mcgbm.taichung.gov.tw", "桃園市": "https://building.tycg.gov.tw",
        "高雄市": "https://buildmis.kcg.gov.tw", "新竹市": "https://build.hccg.gov.tw"}
FIRST = (2021, 8)                                            # 預售備查從 2021/7 開始


ZS = "https://raw.githubusercontent.com/yopoyuan-star/Z-score/main/data/"      # 6/6 網站每天更新的日線、月營收、季財報,直接拿來用
BD = {"2542": "興富發", "2501": "國建", "5522": "遠雄", "6177": "達麗", "2548": "華固", "2540": "愛山林", "2539": "櫻花建", "5534": "長虹", "2348": "海悅", "1436": "華友聯",
      "5525": "順天", "2530": "華建", "2524": "京城", "2545": "皇翔", "2520": "冠德", "5508": "永信建", "1808": "潤隆"}
CT = {"2597": "潤弘", "2546": "根基", "2535": "達欣工", "5511": "德昌", "5515": "建國", "2543": "皇昌", "3703": "欣陸", "2515": "中工", "2516": "新建", "5521": "工信", "5516": "雙喜",
      "5546": "永固-KY", "5547": "久舜", "9933": "中鼎"}
# 在手工程(億元, 1=還沒認列的餘額 / 0=在建工程合約總額, 資料時間, 來源);法說會與新聞,每季人工更新
OH = {"2597": (657, 1, "2026/10", "https://blog.fugle.tw/post/earnings-call-2597-2026-12-04"), "2546": (488, 1, "2026/06", "https://blog.fugle.tw/post/earnings-call-2546-2026-10-01"),
      "2535": (560, 1, "2026/09", "https://money.udn.com/money/story/5612/9889834"), "2543": (1506, 1, "2026/10", "https://blog.fugle.tw/post/earnings-call-2543-2026-12-14"),
      "5515": (590, 1, "2026/09", "https://www.ctee.com.tw/news/20260930700256-439901"), "5511": (600, 1, "2026/11", "https://money.udn.com/money/story/11074/9904285"),
      "3703": (1147, 1, "2026/03", "https://tw.stock.yahoo.com/news/%E7%87%9F%E5%BB%BA%E7%92%B0%E5%B7%A5%E9%9B%86%E5%9C%98%E6%AC%A3%E9%99%B8%E6%8E%A8%E6%A1%88%E7%B8%BD%E9%8A%B7%E9%80%BC%E8%BF%91700%E5%84%84%E5%85%83-%E5%9F%B7%E8%A1%8C%E9%95%B7%EF%BC%9A%E6%88%BF%E5%B8%82%E5%9B%9E%E6%AD%B8%E8%87%AA%E4%BD%8F%E6%BD%AE-091336735.html"),
      "9933": (4981, 0, "2026/09", "https://news.cnyes.com/news/id/6664073"), "5521": (1000, 0, "2026/09", "https://www.ctee.com.tw/news/20260930700256-439901"),
      "2516": (800, 0, "2026/12", "https://www.ctee.com.tw/news/20261222700222-439901"), "2515": (1700, 0, "2026/01", "https://news.cnyes.com/news/id/6323385")}
SP = os.path.join("data", "house_stk.json")


def _ld(p, d):
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return d


def _q(host, cond, start):
    """全國建管系統 opendata:一次最多 100 筆。政府網站憑證鏈常不完整,驗證失敗才改用不驗證(只讀公開資料)"""
    u = f"{host}/opendata/OpenDataSearchUrl.do?" + urllib.parse.urlencode({"d": "OPENDATA", "c": "BUILDLIC", "Start": start, **cond})
    rq = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0 (house dashboard)"})
    try:
        b = urllib.request.urlopen(rq, timeout=40).read()
    except Exception as e:
        if "CERTIFICATE" not in str(e).upper():
            raise
        b = urllib.request.urlopen(rq, timeout=40, context=ssl._create_unverified_context()).read()
    t = b.decode("utf-8", "replace")
    return json.loads(t[t.find("{"): t.rfind("}") + 1]).get("data") or []


def _date(t):
    """115年12月05日、1151205、115/12/05 → 2026-12-05"""
    t = str(t or "").strip()
    m = re.match(r"(\d{2,3})\D+(\d{1,2})\D+(\d{1,2})", t) or re.match(r"(\d{3})(\d{2})(\d{2})$", t)
    if not m:
        return ""
    y, a, b = (int(x) for x in m.groups())
    return f"{y + 1911}-{a:02d}-{b:02d}" if 1 <= a <= 12 and 1 <= b <= 31 else ""


def _sec(t):
    return re.sub(r"\s", "", (t or "").translate(str.maketrans("台恆", "臺恒"))).split("區")[-1]


def _lots(it):
    """一張執照的所有地號 → {(段, '204-1')}"""
    o = set()
    for x in it.get("地號") or []:
        a, b = (re.sub(r"\D", "", str(x.get(k) or "")) for k in ("地號母號", "地號子號"))
        if a and x.get("地段"):
            o.add((_sec(x["地段"]), str(int(a)) + (f"-{int(b)}" if b and int(b) else ""), str(x.get("行政區") or "")))
    return o


def _match(items, case, H, got, city):
    """使照 × 備查案:同地號,且發照日在備查日之後;同一案有多張取最早"""
    idx = {}
    for r in case:
        k = H._lot(r[7]) if len(r) >= 8 else None
        if k:
            idx.setdefault((_sec(k[0]), k[1]), []).append(r)
    n = 0
    for it in items:
        no = str(it.get("核發執照字號") or "")
        d = _date(it.get("發照日期"))
        if not d or "雜" in no:
            continue
        for s, l, dist in _lots(it):
            for r in idx.get((s, l), []):
                if ("區" in dist and r[0] not in dist) or d < r[4]:
                    continue
                u = H._uid(city, r)
                if u not in got or d < got[u][0]:
                    n += u not in got
                    got[u] = [d, _date(it.get("實際開工日期")), _date(it.get("竣工日期")), no]
    return n


def _zs(name):
    b = urllib.request.urlopen(urllib.request.Request(ZS + name, headers={"User-Agent": "Mozilla/5.0"}), timeout=180).read()
    return csv.reader(io.TextIOWrapper(gzip.GzipFile(fileobj=io.BytesIO(b)), encoding="utf-8"))


def _news(q):
    u = "https://news.google.com/rss/search?" + urllib.parse.urlencode({"q": q + " when:60d", "hl": "zh-TW", "gl": "TW", "ceid": "TW:zh-Hant"})
    b = urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=30).read()
    o, seen = [], set()
    for it in ET.fromstring(b).iter("item"):
        t, l, sr = ((it.findtext(k) or "").strip() for k in ("title", "link", "source"))
        t = t[: -len(sr) - 3] if sr and t.endswith(" - " + sr) else t
        try:
            d = datetime.strptime(it.findtext("pubDate") or "", "%a, %d %b %Y %H:%M:%S %Z").strftime("%Y-%m-%d")
        except ValueError:
            continue
        if t and l.startswith("https://") and t[:16] not in seen:
            seen.add(t[:16])
            o.append([d, t, l, sr])
    return sorted(o, reverse=True)[:8]


def _six():
    """6/6 網站現在是持有中還是出場中(讀網頁上的狀態文字);讀不到回傳空字串"""
    b = urllib.request.urlopen(urllib.request.Request(ZS.replace("/data/", "/docs/zscore.html"), headers={"User-Agent": "Mozilla/5.0"}), timeout=180).read().decode("utf-8", "replace")
    m = re.search(r"6/6 (持有中|出場中):", b)
    return m[1] if m else ""


NOW = lambda: datetime.now(TW)
LP = "data/house_lamp.json"                                     # 亮過燈的股票:[類別, 代號, 名稱, 第一次亮燈日, 最後亮燈日, 當時股價, 建設高峰年, 亮過紅燈=1]


def _lamp_mem(J, FN):
    """記住哪些股票亮過燈,之後才能提醒「續抱、該賣了」。建設:2~6 月續抱,6/13 起提醒賣出;營造:從第一次亮燈起算,滿一年提醒"""
    new, R = not os.path.exists(LP), _ld(LP, [])
    now = NOW()
    td = f"{now:%Y-%m-%d}"
    dd = lambda a: (now.replace(tzinfo=None) - datetime.strptime(a, "%Y-%m-%d")).days
    R = [x for x in R if (x[0] == "bd" and td <= f"{x[6]}-07-31") or (x[0] == "ct" and dd(x[3]) <= 395)]
    red = int(J["six"] == "持有中")
    for t, L in (("bd", J["bd"] if J["win"] else []), ("ct", [z for z in J["ct"] if z[7] >= 2])):
        for z in L:
            px = z[3]
            x = next((q for q in R if q[0] == t and q[1] == z[0] and (t == "ct" or q[6] == J["y"])), None)
            if not x:
                R.append([t, z[0], z[1], td, td, px, J["y"], red if t == "bd" else 1, int(not new)])
            else:
                if t == "bd" and red and not x[7]:                # 橘燈轉紅燈:從這天重新起算
                    x[3], x[5], x[7], x[8] = td, px, 1, 1
                x[4] = td
    J["mem"] = [x + [(FN.get(x[1]) or {}).get("px")] for x in R]
    J["td"] = td
    json.dump(R, open(LP, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    return J


def _score(f, m):
    """營造股排名分數 0~4(2014 年起每月回測,分數越高後一年報酬越好,前後段一致)。
    獲利成長 50% 以內 2 分、50~100% 1 分、翻倍以上 0 分;近三月營收年增 1 分;本益比 9~13 倍 1 分。同分時獲利成長較平穩的排前面"""
    g = f["ltm"] / f["eb"] - 1 if f["eb"] and f["eb"] > 0 else 9
    M = {a[0]: a[1] for a in m or []}
    ks = sorted(M)[-3:]
    p = [M.get(f"{int(k[:4]) - 1}{k[4:]}") for k in ks]
    rg = sum(M[k] for k in ks) / sum(p) - 1 if len(ks) == 3 and all(p) else None
    return (2 if g < .5 else 1 if g < 1 else 0) + int((rg or 0) > 0) + int(f["pe"] >= 9), round(g * 100), None if rg is None else round(rg * 100), g


def _trend(v):
    """還原權息後:(半年漲跌 %, 離 240 日線 %)"""
    e, fa, w = {a[0]: a[1] for a in v.get("e") or []}, 1, []
    for a in reversed(v.get("k") or []):
        w.append(a[4] * fa)
        fa *= e.get(a[0], 1)
    return ((w[0] / w[126] - 1) * 100, (w[0] / (sum(w[:240]) / 240) - 1) * 100) if len(w) >= 240 else (None, None)


def _mm(K, ev, i):
    """第 i 日之後,收盤(還原權息)比第 i 日收盤最多跌、最多漲幾 % → [最大跌, 日期, 最大漲, 日期];沒跌過/沒漲過 = 0"""
    e, fa, lo, hi = dict(ev), 1, [0, ""], [0, ""]
    ds = sorted(e)
    for a, b in zip(K[i:], K[i + 1:]):
        for t in ds:
            if a[0] < t <= b[0]:
                fa *= e[t]
        x = round((b[4] / (K[i][4] * fa) - 1) * 100, 1)
        lo, hi = ([x, b[0]] if x < lo[0] else lo), ([x, b[0]] if x > hi[0] else hi)
    return lo + hi


def _since(c, v, ok, start=""):
    """訊號從哪天開始:一天一天往回,用當天看得到的股價、財報(法定公布期限)、月營收(次月 11 日)重算;中間斷掉 5 個交易日以內算同一次。
    回傳 [日期, 當時收盤, 到現在漲跌%(含權息), 1=已回推到頭, 訊號隔天買抱滿一年(252 個交易日)的報酬%(扣成本,還沒滿 = None), 進場後最大跌%, 日期, 最大漲%, 日期](收盤價、含權息,和當時收盤比)"""
    K, ev = v.get("k") or [], v.get("e") or []
    pub = lambda q: {"1": f"{q[:4]}-05-16", "2": f"{q[:4]}-08-15", "3": f"{q[:4]}-11-15", "4": f"{int(q[:4]) + 1}-04-01"}[q[5]]
    mp = lambda m: (lambda y, n: f"{y + (n == 12)}-{n % 12 + 1:02d}-11")(int(m[:4]), int(m[5:7]))
    F, M = [(pub(q), q, x) for q, x in v["f"].items()], [(mp(a[0]), a) for a in v["m"]]
    first, miss, i, end = None, 0, len(K) - 1, 0
    while i >= 60:
        d = K[i][0]
        if d < start:
            end = 1
            break
        t = {"k": K[max(0, i - 260):i + 1], "e": [e for e in ev if e[0] <= d], "f": {q: x for p, q, x in F if p <= d}, "m": [a for p, a in M if p <= d]}
        try:
            g = _fin({c: t})[0].get(c)
            hit = bool(g and ok(g, t))
        except Exception:
            hit = False
        if hit:
            first, miss = i, 0
        else:
            miss += 1
            if miss > 5:
                break
        i -= 1
    if first is None:
        return None
    fa = 1
    for t, q in ev:
        fa *= q if t > K[first][0] else 1
    y1, a, b = None, first + 1, first + 253
    if b < len(K):
        fb = 1
        for t, q in ev:
            fb *= q if K[a][0] < t <= K[b][0] else 1
        y1 = round((K[b][4] / (K[a][4] * fb) - 1.0047) * 100, 1)
    return [K[first][0], K[first][4], round((K[-1][4] / (K[first][4] * fa) - 1) * 100, 1), int(end or i < 60), y1, *_mm(K, ev, first)]


def _cto(f):
    return bool(f["pe"] and f["pe"] <= 13 and f["eb"] is not None and f["ltm"] > f["eb"] and f["am"] >= 3)


def _bsc(x, v):
    m6, dv = _trend(v)
    return (2 if x >= 1 else 1 if x >= .7 else 0) + int((m6 or 0) > 10) + int((dv or 0) > 5)


def _lamp(D, TT, FN, d):
    """可以買的營建股。條件和回測一致:
    建設 = 明年(10/31~1/31 看下一年)排名分數 3 分以上:估計交屋入帳 ÷ 近 12 個月營收(1 倍以上 2 分、0.7 倍以上 1 分)、半年漲 10% 以上 1 分、
           股價高於年線 5% 以上 1 分;6/6 出場中時報酬差很多,改亮橘燈
    營造 = 本益比 <= 13、近四季 EPS 高於去年、日均成交 >= 300 萬;回測不受 6/6 影響"""
    now = NOW()
    md, y = (now.month, now.day), now.year + (now.month >= 7)
    win = md >= (10, 31) or md <= (1, 31)
    a, b = [], []
    SM = _ld(SP, {}).get("s", {})
    for c, n in BD.items():
        f = FN.get(c)
        if not f or not f["r12"]:
            continue
        L = [o for o in D if o["code"] == c and o["s"] // 10 == y and o["s"] != 20260 and o["amt"]]
        tt = next((t for t in TT if t[0] == n and t[1] == y), None)
        rs = max(0, tt[2] - sum(o["amt"] for o in L)) if tt else 0
        w = re.match(r"權益([\d.]+)", tt[3]) if tt else None
        k = (float(w[1]) / tt[2] if w else 1) * (rs * .74 + sum(o["amt"] * (.74 if o["lo"] is None else min(.74, (o["lo"] + o["hi"]) / 200)) for o in L))
        x, (m6, dv) = k / f["r12"], _trend(SM.get(c, {}))
        sc = (2 if x >= 1 else 1 if x >= .7 else 0) + int((m6 or 0) > 10) + int((dv or 0) > 5)
        a.append([c, n, round(x, 2), f["px"], sc, None if m6 is None else round(m6), None if dv is None else round(dv), int(not tt and x < 1), int(f["am"] < 3), x, f["pe"], _since(c, SM[c], lambda g, t, k=k: g["r12"] and _bsc(k / g["r12"], t) >= 3, f"{y - 1}-10-31") if win and sc >= 3 and c in SM else None])
    for c, n in CT.items():
        f = FN.get(c)
        if f and _cto(f):
            z = _score(f, SM.get(c, {}).get("m"))
            b.append([c, n, f["pe"], f["px"], f["xo"], f["xe"], f["cpe"], *z, _since(c, SM[c], lambda g, t, lo=z[0] < 2: _cto(g) and (lo or _score(g, t["m"])[0] >= 2)) if c in SM else None])
    return {"d": d, "y": y, "six": _ld(SP, {}).get("six", ""), "win": int(win), "bd": [z for z in sorted(a, key=lambda z: (-z[4], -z[9])) if z[4] >= 3 and not z[8]], "br": sorted(a, key=lambda z: (-z[4], -z[9])) if win else [], "ct": sorted(b, key=lambda z: (-z[7], z[10]))}


LCSS = ("<style>.lsr{margin-top:8px;background:#fff8dc;border:1px solid #e6cf7a;border-radius:9px;padding:6px 10px;font-size:13.5px;line-height:1.65;color:#4a3b00}.lsnw{margin-top:6px;font-weight:800;color:#c00000;font-size:13.5px}"
        ".agt{font-size:12.5px;line-height:1.5;margin-top:3px;color:#444}.agt b{display:inline-block;border-radius:9px;padding:0 8px;margin-right:6px;color:#fff;background:#2f6fb3}.agt.b b{background:#1f8a4c}.agt.c b{background:#7a7f8a}.agt.d b{background:#d97706}.agt.e b,.agt.f b{background:#a61b1b}.mmx{font-size:12.5px;color:#444;margin-top:2px}.mmx span{display:inline-block;margin-right:12px;white-space:nowrap}.mmx i{font-style:normal;color:#888;font-size:11.5px;margin-left:4px}.sgd{font-size:12.5px;color:#444;margin-top:2px}.lrs{margin:6px 0}.lrk{display:grid;grid-template-columns:30px 190px 1fr;gap:4px 10px;align-items:center;background:#fff;border:1.5px solid #e60000;border-radius:9px;padding:5px 10px;margin:5px 0}.lrk .no{font-size:20px;color:#c00000;text-align:center}.lrk .lsk{color:#c00000;font-size:15.5px;font-weight:800;text-decoration:none;white-space:nowrap;line-height:1.35}.lrk .lsk small{display:block;font-size:12px;font-weight:500;color:#666;margin:0}.lrk .pe{color:#222;font-weight:700}.lrk .wy{font-size:13px;line-height:1.5;color:#333}.lrk .sq{color:#c00000;font-weight:700;margin-right:8px;white-space:nowrap}.half .lrk{border-color:#ef7d00}.half .lrk .no,.half .lrk .lsk,.half .lrk .sq{color:#a85b00}.half .lbt table{background:#fff}.lrk.lo,.half .lrk.lo{border-color:#b8bec7;background:#f7f8fa}.lrk.lo .no,.lrk.lo .lsk,.lrk.lo .sq,.half .lrk.lo .no,.half .lrk.lo .lsk,.half .lrk.lo .sq{color:#66717f}"
        "@media(max-width:520px){.lrk{grid-template-columns:26px 1fr}.lrk .wy{grid-column:1/-1}}.lbt{margin:8px 0;font-size:13px;line-height:1.6}.lbt summary{cursor:pointer;color:#1a5fb4;font-weight:700}.lbw{overflow-x:auto}.lbt table{border-collapse:collapse;font-size:12.5px;white-space:nowrap;margin:6px 0;width:auto}.lbt th,.lbt td{padding:4px 8px;border-bottom:1px solid #ecd3d3;text-align:right}.al.sell{background:#fff7ec;border-color:#d35400}.al.sell .alh{background:#d35400}</style>")


def _lamp_html(J, link):
    """警示燈(首頁和資料庫頁共用)。link=True 時股名連到資料庫頁並打開 K 線"""
    if not J["d"]:
        return ""
    nm = lambda c, n, t: (f"<a class=lsk href='pipeline.html?k={c}'>" if link else f"<button type=button class='sk lsk' data-k='{c}'>") + f"{n} {c}<small>{t}</small>" + ("</a>" if link else "</button>")
    six, dt, o = J["six"], J["d"].replace("-", "/"), ""
    pet = lambda pe: "<b class=pe>目前本益比 " + ("—(近四季虧損)" if pe is None else "100 倍以上(獲利很少)" if pe > 100 else f"{pe} 倍") + "</b>"
    def mmt(q):
        if len(q) < 9:
            return ""
        f = lambda a, d, c, w, z: f"<span>{w} " + (f"<b style='color:{c}'>{a:+.1f}%</b><i>{int(d[:4]) % 100}/{int(d[5:7])}/{int(d[8:10])}</i>" if d else f"<b>{z}</b>") + "</span>"
        return "<div class=mmx>進場後 " + f(q[7], q[8], "#d9382f", "最大漲", "沒漲過") + f(q[5], q[6], "#1f9d55", "最大跌", "沒跌過") + "</div>"
    def sgt(q, w=""):
        if not q:
            return ""
        n_ = (datetime.strptime(J.get("td", J["d"]), "%Y-%m-%d") - datetime.strptime(q[0], "%Y-%m-%d")).days
        cl = "#d9382f" if q[2] > 0 else "#1f9d55"
        return (f"<div class=sgd>🗓 <b>{q[0].replace('-', '/')}</b> {w if q[3] and w else '出現訊號'}({n_} 天前)・當時 {q[1]} 元 → 現在 <b style='color:{cl}'>{q[2]:+.1f}%</b></div>" + mmt(q))
    def agt(q):                                             # 亮燈多久 → 過去同樣時間買進的成績(營造 2 分以上,見熄燈回測表)
        if not q:
            return ""
        n_ = (datetime.strptime(J.get("td", J["d"]), "%Y-%m-%d") - datetime.strptime(q[0], "%Y-%m-%d")).days
        k, t = (("a", "亮 90 天內|過去這時買、抱一年:勝率 62%・賺賠比 3.06・平均 +18.3%,最差一成 −19%,建議分批") if n_ <= 90 else
                ("b", "亮超過 90 天|過去這時買、抱一年:勝率 82%・賺賠比 2.63・平均 +23.8%,最差一成 −9%") if n_ <= 365 else
                ("c", ("已滿一年|" + f"訊號隔天買、抱滿一年 {q[4]:+.1f}%,照規則可以{'獲利了結' if q[4] > 0 else '賣出'}" if len(q) > 4 and q[4] is not None else "亮超過一年|") + ("" if q[2] >= 40 else "。現在才買的樣本太少,沒有成績可參考")))
        L = [(k, t)]
        if q[2] < 0 and len(q) > 5 and q[5] <= -20:
            L.append(("f", "⚠ 跌超過 20%|訊號時就買的,過去 18 次只有 1 次滿一年時賺錢,平均 −16.8%。燈還亮著卻跌這麼多,過去只有 2 次,先不要急著加碼"))
        elif q[2] < 0:
            L.append(("d", "📉 還在跌|訊號後還在跌時買、抱一年:勝率 74%・賺賠比 3.17・平均 +22.4%,最差一成 −11%。和小漲時買差不多,還可以買,先分批"))
        elif q[2] >= 40:
            L.append(("e", "漲多不追|訊號後漲 40% 以上才買:過去只有 9 筆,勝率 44%、平均 +6.3%"))
        return "".join("<div class='agt {}'><b>{}</b>{}</div>".format(k, *t.split("|")) for k, t in L)
    def rowb(i, z):
        c, n, x, px, sc, m6, dv, part, thin, _, pe, sg = z
        w = [f"{J['y']} 年交屋估近一年營收的 {x} 倍" + ("(公司沒給全年數字,可能低估)" if part else "") if x else f"{J['y']} 年交屋金額沒公布,可能低估"] + ([f"半年 {m6:+d}%", f"離年線 {dv:+d}%"] if m6 is not None and dv is not None else ["股價資料不足"])
        return (f"<div class='lrk{'' if sc >= 3 and not thin else ' lo'}'><b class=no>{i}</b>" + nm(c, n, f"{pet(pe)}<br>{px} 元") + f"<div class=wy><span class=sq>{'●' * sc}{'○' * (4 - sc)} {sc} 分</span>{'・'.join(w)}"
                + ("<br><b style='color:#c0392b'>⚠ 每天成交不到 300 萬,不容易買賣</b>" if thin else "") + sgt(sg, "買進期開始就符合") + "</div></div>")
    BR = [(i, z) for i, z in enumerate(J.get("br", []), 1)]
    lit = {z[0] for z in J["bd"]}
    B = "<div class=lrs>" + "".join(rowb(i, z) for i, z in BR if z[0] in lit) + "</div>"
    TA = "".join(f"<tr><td>{a}</td>" + "".join(f"<td>{x}</td>" for x in b.split("|")) + "</tr>" for a, b in (
        ("4 分", "40|+27.5%|85%|7.09|−1%|+9.3%|+34.4%"), ("3 分", "36|+14.7%|75%|3.47|−6%|+11.6%|+15.8%"), ("2 分", "109|+5.1%|59%|1.52|−14%|+6.1%|+4.2%"),
        ("1 分", "67|+1.5%|63%|0.79|−17%|+0.9%|+2.0%"), ("0 分", "56|−6.0%|38%|0.70|−26%|−7.2%|−4.8%"), ("全部", "308|+6.3%|61%|1.50|−16%|+2.8%|+9.0%"),
        ("3~4 分,6/6 持有中", "47|+29.9%|87%|9.91|−0%|+8.2%|+33.0%"), ("3~4 分,6/6 出場中", "29|+7.7%|69%|2.04|−8%|+11.3%|+3.8%")))
    TA = (f"<details class=lbt><summary>🏗 建設公司全部 {len(BR)} 家排名(點開)</summary><div class=lrs>" + "".join(rowb(i, z) for i, z in BR) + "</div></details>"
          "<details class=lbt><summary>📊 建設公司排名怎麼來的、回測表(點開)</summary><div>明年交屋入帳是近一年營收的 1 倍以上 2 分、0.7~1 倍 1 分;股價半年漲 10% 以上 1 分;高於年線 5% 以上 1 分。同分時,交屋倍數大的排前面。"
          "和營造公司相反:建設公司要買已經轉強的,不是買便宜。</div><div class=lbw><table><tr><th>分數<th>筆數<th>平均<th>勝率<th>賺賠比<th>最差一成<th>2014~2019<th>2020 起</tr>" + TA
          + "</table></div><div>1 月底隔天買、抱到 6 月底,已扣成本 0.47%。回測的交屋倍數用的是事後的實際營收,現在只能用估的,所以實際效果會打折;只含現在還在交易的公司。</div></details>") if BR else ""
    def row(i, z):
        c, n, pe, px, xo, xe, cp, sc, g, rg, g0, sg = z
        w = [f"獲利 {g:+d}%" + ("(平穩)" if g0 < .5 else "(偏快)" if g0 < 1 else "(暴增,難持續)"), "營收看不到" if rg is None else f"近三月營收 {rg:+d}%"]
        return (f"<div class='lrk{' lo' if sc < 2 else ''}'><b class=no>{i}</b>" + nm(c, n, f"{pet(pe)}<br>{px} 元") + f"<div class=wy><span class=sq>{'●' * sc}{'○' * (4 - sc)} {sc} 分</span>{'・'.join(w)}"
                + (f"<br><b style='color:#c0392b'>⚠ 業外 EPS 約 {xe}・本業本益比 {cp or chr(8212)}</b>" if xo or (cp or 99) > 13 else "") + sgt(sg) + (agt(sg) if sc >= 2 else "") + "</div></div>")
    CR = [(i, z) for i, z in enumerate(J["ct"], 1)]
    C, C0 = ("".join(row(i, z) for i, z in CR if (z[7] >= 2) == b) for b in (True, False))
    n2 = sum(z[7] >= 2 for z in J["ct"])
    TB = "".join(f"<tr><td>{a}</td>" + "".join(f"<td>{x}</td>" for x in b.split("|")) + "</tr>" for a, b in (
        ("4 分", "68|+31.4%|81%|5.68|−2%|+20.3%|+34.0%"), ("3 分", "104|+24.1%|76%|3.91|−6%|+9.7%|+33.4%"), ("2 分", "137|+14.3%|64%|2.04|−23%|+4.3%|+21.4%"),
        ("1 分", "34|+1.8%|53%|1.25|−15%|−0.2%|+3.8%"), ("0 分", "26|−12.5%|19%|0.66|−30%|−14.0%|−10.7%"), ("全部", "369|+17.2%|66%|2.53|−18%|+5.0%|+24.8%")))
    TB = ("<details class=lbt><summary>📊 排名怎麼來的、回測表(點開)</summary><div>獲利成長 50% 以內 2 分、50~100% 1 分、翻倍以上 0 分;近三月營收比去年好 1 分;本益比 9~13 倍 1 分。同分時,獲利成長比較平穩的排前面。"
          "獲利暴增和本益比特別低,常常是賺了一次性的錢,隔年掉回來。</div><div class=lbw><table><tr><th>分數<th>筆數<th>平均<th>勝率<th>賺賠比<th>最差一成<th>2014~2019<th>2020 起</tr>" + TB
          + "</table></div><div>每月底看一次、隔天買、抱一年,已扣成本 0.47%。時間重疊多,實際獨立的機會比筆數少;只含現在還在交易的 12 檔,中鼎不在回測名單裡。</div></details>")
    TD = "".join(f"<tr><td style='text-align:left'>{a}</td>" + "".join(f"<td>{x}</td>" for x in b.split("|")) + "</tr>" for a, b in (
        ("<b>抱滿一年</b>", "79|<b>+25.4%</b>|68%|2.86|−21%|+6.5%|+38.3%"), ("　扣掉皇昌 2023 那次", "78|+15.9%|68%|1.98|−21%|+6.5%|+22.4%"), ("熄燈就賣", "79|+8.3%|66%|2.54|−9%|+2.5%|+12.3%"),
        ("亮燈 90 天內買", "163|+18.3%|62%|3.06|−19%|+3.9%|+28.7%"), ("亮超過 90 天才買", "146|+24.7%|83%|2.70|−8%|+15.0%|+28.8%"), ("　其中 91~365 天", "141|+23.8%|82%|2.63|−9%|+15.0%|+27.6%"), ("　其中超過一年", "5|樣本太少|—|—|—|—|—")))
    TD = ("<details class='lbt lof'><summary>📊 熄燈要不要賣、亮很久還能買嗎?回測表(點開)</summary><div><b>熄燈不等於要賣</b>,照規則抱滿一年。皇昌 2023 年那次一年漲了 770%,把平均拉高很多;扣掉後是 +15.9%,還是比熄燈就賣好。<b>亮 91 天到一年也不算太晚</b>,過去的成績沒有比較差;超過一年的只有 5 筆,還看不出來。</div>"
          "<div class=lbw><table><tr><th style='text-align:left'>做法<th>筆數<th>平均<th>勝率<th>賺賠比<th>最差一成<th>2019 以前<th>2020 起</tr>" + TD
          + "</table></div><div>營造公司 2 分以上,已扣成本 0.47%。前三列是亮燈隔天買;熄燈就賣的持有時間比較短,平均本來就會低一些,但最差時也賠得比較少。其他列是每月底看一次、隔天買、抱一年。時間重疊多,實際獨立的機會比筆數少;只含現在還在交易的公司。以上是歷史統計/回測,不是投資建議。</div></details>")
    TU = "".join(f"<tr><td style='text-align:left'>{a}</td>" + "".join(f"<td>{x}</td>" for x in b.split("|")) + "</tr>" for a, b in (
        ("<b>還在跌</b>", "102|+22.4%|74%|3.17|−11%|+8.0%|+33.9%"), ("漲 0~20%", "166|+22.0%|72%|2.80|−17%|+5.5%|+30.1%"),
        ("漲 20~40%", "32|+18.9%|75%|2.15|−11%|+22.3%|+17.2%"), ("<b>漲 40% 以上</b>", "9|+6.3%|44%|2.76|−13%|—|+6.3%"), ("全部", "309|+21.3%|72%|2.86|−14%|+8.2%|+28.7%")))
    TU = ("<details class='lbt lup'><summary>📊 訊號後還在跌、已經漲一段,還能買嗎?回測表(點開)</summary><div><b>還在跌可以分批買</b>,成績和小漲時差不多,不用怕,但也沒有特別好。<b>漲 40% 以上不要追</b>。</div>"
          "<div class=lbw><table><tr><th style='text-align:left'>訊號後漲跌<th>筆數<th>平均<th>勝率<th>賺賠比<th>最差一成<th>2019 以前<th>2020 起</tr>" + TU
          + "</table></div><div>營造公司 2 分以上、燈還亮著,每月底看一次、隔天買、抱一年,已扣成本 0.47%。漲 40% 以上只有 9 筆、3 檔股票,其中 6 筆是德昌 2023 年那次,只能當提醒。時間重疊多,實際獨立的機會比筆數少;只含現在還在交易的公司。以上是歷史統計/回測,不是投資建議。</div></details>")
    TM = "".join(f"<tr><td style='text-align:left'>{a}</td>" + "".join(f"<td>{x}</td>" for x in b.split("|")) + "</tr>" if b else f"<tr><td colspan=8 style='text-align:left;background:#fbeeee;font-weight:700'>{a}</td></tr>" for a, b in (
        ("一年內最多跌過多少", ""), ("不到 5%", "33|+37.1%|94%|16.97|+2%|+27.3%|+43.4%"), ("5~10%", "11|+18.5%|91%|3.13|+1%|+8.9%|+30.1%"), ("10~20%", "16|+7.0%|69%|1.95|−8%|+4.1%|+7.7%"), ("<b>20% 以上</b>", "18|−16.8%|6%|1.98|−32%|−21.3%|−11.2%"),
        ("一年內最多漲過多少", ""), ("不到 10%", "18|−13.2%|11%|0.06|−27%|−14.3%|−10.5%"), ("10~20%", "18|−0.3%|72%|0.36|−16%|+0.2%|−0.7%"), ("20~40%", "22|+14.9%|86%|1.07|−2%|+17.9%|+14.0%"), ("40% 以上", "20|+57.7%|95%|14.96|+28%|+43.2%|+65.5%"),
        ("要不要停損、停利", ""), ("<b>抱滿一年</b>", "78|+15.9%|68%|1.98|−21%|+6.5%|+22.4%"), ("跌 10% 停損", "78|+13.2%|53%|3.17|−12%|+7.9%|+16.9%"), ("跌 20% 停損", "78|+14.7%|67%|1.80|−21%|+6.3%|+20.5%"),
        ("漲 20% 停利", "78|+8.8%|73%|1.14|−19%|+2.6%|+13.0%"), ("漲 40% 停利", "78|+12.1%|69%|1.54|−21%|+5.9%|+16.5%")))
    TM = ("<details class='lbt lmm'><summary>📊 進場後通常會跌多少、漲多少?要不要停損停利?回測表(點開)</summary><div>亮燈隔天買、抱一年,<b>中間最多跌的中位數是 −7%,最多漲的中位數是 +25%</b>。最後有賺的,中間通常只跌 4% 左右;最後賠的,中間通常跌過 25%。</div>"
          "<div><b>停利會變差</b>,大賺的那幾次會太早賣掉。<b>跌 10% 停損</b>平均少一點,但最差時賠得比較少,怕大賠的人可以用。</div>"
          "<div class=lbw><table><tr><th style='text-align:left'>情況<th>筆數<th>平均<th>勝率<th>賺賠比<th>最差一成<th>2019 以前<th>2020 起</tr>" + TM
          + "</table></div><div>營造公司 2 分以上,用收盤價算、含股利,已扣成本 0.47%。已扣掉皇昌 2023 年那次(一年漲 770%),不然平均會被拉高。上面兩組是事後才知道的結果,用來看手上的股票算不算正常,不能拿來當買進條件。只含現在還在交易的公司。以上是歷史統計/回測,不是投資建議。</div></details>")
    red, half = [], ""
    mem, td = J.get("mem", []), J.get("td", J["d"])
    age = lambda a: (datetime.strptime(td, "%Y-%m-%d") - datetime.strptime(a, "%Y-%m-%d")).days
    md_ = lambda a: f"{int(a[5:7])}/{int(a[8:10])}"
    chg = lambda x: f"{x[5]} → {x[9]} 元({(x[9] / x[5] - 1) * 100:+.0f}%,未含股利)" if x[9] and x[5] else ""
    rule = lambda L: "<div class=lsr><b>📌 規則提醒</b>" + "".join(f"<div>{a}</div>" for a in L) + "</div>"
    nw = {(x[0], x[1]) for x in mem if x[8] and age(x[3]) <= 12}
    new = lambda t, L: (lambda N: f"<div class=lsnw>🆕 這次剛亮:{'、'.join(N)}</div>" if N else "")([n for c, n, *_ in L if (t, c) in nw])
    see = "6/6 狀態是這次更新時讀到的,買之前先看 <a href='https://yopoyuan-star.github.io/Z-score/zscore.html'>6/6 首頁</a>"
    if J["win"] and BR and not J["bd"]:
        half = f"<div class=alo><span class=dot></span>建設公司:目前沒有 3 分以上的{TA}</div>"
    if J["bd"] and J["win"]:
        t = f"<b>建設公司 優先順序</b>(排名 3 分以上,1 月底前買、抱到 {J['y']} 年 6 月底){B}"
        R_ = rule([f"<b>何時買</b>:{J['y'] - 1} 年 10 月底到 {J['y']} 年 1 月底,而且 6/6 要持有中", f"<b>何時賣</b>:{J['y']} 年 6 月底,6 月中會在這裡提醒你", f"<b>警示亮多久</b>:只在 10 月底到隔年 1 月底亮,之後改成續抱提醒,到 {J['y']} 年 7 月底結束",
                   "<b>不要做</b>:2 月以後才追;交屋高峰過了還抱著;看到本益比或估值燈便宜就買", see])
        if six == "持有中":
            red.append((len(J["bd"]), t + "<div class=lsn>回測:3 分以上、6/6 持有中,1 月底買抱到 6 月底 47 筆,平均 +29.9%,勝率 87%,賺賠比 9.91,最差一成 −0%。多數集中在 2020 年以後,前段只有 6 筆</div>" + new("bd", J["bd"]) + TA + R_))
        else:
            half = (f"<div class='alo half'><span class=dot></span><b>建設公司有 {len(J['bd'])} 檔排名 3 分以上,但{'6/6 出場中' if six else '讀不到 6/6 狀態'}:先觀察或只買小量</b>{B}"
                    "回測:3 分以上、6/6 出場中,1 月底買抱到 6 月底 29 筆,平均 +7.7%,勝率 69%,賺賠比 2.04,最差一成 −8%;6/6 持有中時 47 筆平均 +29.9%。等 6/6 買回再亮紅燈" + new("bd", J["bd"]) + TA + R_ + "</div>")
    if n2:
        red.append((n2, f"<b>營造公司 優先順序</b>(本益比 13 倍以下、獲利比去年好,抱一年)<div class=lrs>{C}</div>" + (f"<div class=lsn style='margin-top:8px'><b>墊底,先不要買</b>:條件有過,但 0~1 分的回測 60 筆平均 −4.4%,勝率 38%,賺賠比 0.82,最差一成 −27%</div><div class=lrs>{C0}</div>" if C0 else "") + TB + TD + TU + TM
                    + "<div class=lsn>整體回測:121 筆,平均 +19.6%,勝率 74%,賺賠比 2.23,最差一成 −13%;6/6 持有中或出場中,結果差不多。但 2019 年以前比較差(+5.1%、勝率 57%)。對照每月底都買是 +14.3%、勝率 60%</div>" + new("ct", [z for z in J["ct"] if z[7] >= 2])
                    + rule(["<b>何時買</b>:亮燈就可以分批買,不用等 6/6,先從前面的名次看起", "<b>何時賣</b>:買進滿一年。網頁從記錄到亮燈那天開始算(最早 2026/12/27),滿一年會在這裡提醒你",
                            "<b>標籤怎麼看</b>:📉 還在跌 = 訊號後到現在是跌的,條件還符合就可以分批買;漲多不追 = 訊號後漲 40% 以上;⚠ 跌超過 20% = 訊號時買的過去大多賠錢,先不要加碼;已滿一年 = 訊號時買的照規則到期", "<b>進場後最大漲、最大跌</b>:訊號那天的收盤價當進場價,看之後每天收盤最多漲跌多少,含股利", "<b>訊號日期</b>:用當時看得到的股價、月營收和財報公布期限往回推算,漲跌含配股配息。中間斷掉 5 個交易日以內算同一次", "<b>警示亮多久</b>:條件還符合就一直亮,不符合時下次更新熄掉。2014 年以來 83 次,中位數 88 天,約兩成不到 10 天。<b>熄燈不等於要賣</b>,上面有回測表", "<b>注意</b>:標 ⚠ 的是業外賺比較多,明年不一定還有"])))
    pend = ""
    H_ = [x for x in mem if x[0] == "bd" and not J["win"] and f"{x[6]}-02-01" <= td <= f"{x[6]}-07-31"]
    chip = lambda L: "<div class=lsw>" + "".join(nm(x[1], x[2], f"{md_(x[3])} 亮{'紅' if x[7] else '橘'}燈<br>{chg(x)}") for x in L) + "</div>"
    if H_:
        yy = H_[0][6]
        if td >= f"{yy}-06-13":
            pend += (f"<div class='al sell'><div class=alh><span class=dot></span>⏰ 建設股{'到期了,該賣了' if td >= f'{yy}-06-28' else '6 月底要賣'}:{len(H_)} 檔</div><div class=lsb>{yy} 年交屋的規則是抱到 6 月底。{chip(H_)}"
                     "<div class=lsn>回測:高峰年結束後,12 月底買抱到隔年 6 月底 81 筆,平均 +5.2%,勝率 46%,賺賠比 1.95,最差一成 −24%,所以不要一直抱下去</div></div></div>")
        else:
            pend += (f"<div class='alo half'><span class=dot></span><b>建設股續抱中:{len(H_)} 檔,抱到 {yy} 年 6 月底</b>{chip(H_)}現在不要再追買(買進時間是 1 月底以前)。"
                     + ("6/6 已經出場:這條規則回測是照抱到 6 月底。中途遇到 6/6 出場的 14 筆,照抱平均 +13.4%、勝率 79%、賺賠比 4.95、最差一成 −2%;跟著賣 +4.4%、57%、1.95、−8%。但只有 2020、2021 兩年,樣本少。" if six == "出場中" else "") + "</div>")
    Y_ = [x for x in mem if x[0] == "ct" and 355 <= age(x[3]) <= 395]
    if Y_:
        pend += (f"<div class='al sell'><div class=alh><span class=dot></span>⏰ 營造股抱滿一年:{len(Y_)} 檔</div><div class=lsb>規則是抱一年。如果現在還在下面的買進名單裡,可以當成新的一次重新評估;不在名單裡就照規則賣出。{chip(Y_)}</div></div>")
    if red:
        o = (f"<div class=al><div class=alh><span class=dot></span>營建股可以買:{sum(n for n, _ in red)} 檔</div><div class=als>點股名看 K 線、EPS 和新聞・股價到 {dt}" + (f"・6/6 {six}" if six else "") + "</div>"
             + "".join(f"<div class=lsb>{t}</div>" for _, t in red) + "<div class=lsb style='font-size:12px;color:#777'>⚠ 業外 = 近四季 EPS 估計來自投資、處分資產等的部分,不一定每年都有;占四分之一以上,或只算本業時本益比超過 13 倍,就會標出來。條件篩選,不是保證會漲。分批買,單一檔不要太多。</div></div>")
    return LCSS * bool(o or half or pend) + pend + o + half or f"<div class=alo><span class=dot></span>營建股買點燈:未亮。目前沒有符合條件的公司(股價到 {dt})</div>"


def _xr(y, codes):
    """上市除權息、減資:{(代號, 日期): 參考價 ÷ 前一日收盤}"""
    o = {}
    x = json.loads(urllib.request.urlopen(urllib.request.Request(f"{ZS}stk/xr/{y}.json", headers={"User-Agent": "Mozilla/5.0"}), timeout=180).read())
    num = lambda v: float(re.sub(r"[^0-9.]", "", str(v)) or 0)
    for key in ("tw_div", "tw_red"):
        for z in (x.get(key) or {}).get("data") or []:
            c, g = str(z[1]).strip(), re.findall(r"\d+", str(z[0]))
            if c in codes and len(g) >= 3 and num(z[3]) and num(z[4]):
                d = f"{int(g[0]) + 1911}-{int(g[1]):02d}-{int(g[2]):02d}"
                o[c, d] = o.get((c, d), 1) * num(z[4]) / num(z[3])
    return o


DP = "data/house_div.json"                                      # 證交所除權息明細(現金、每千股配股),抓過的不重抓
DSEED = "254620220801:2.6|100;234820220802:7|100;253920220831:0.198762|139.1;254020220919:3.5|650;180820220926:2|150;254220220926:4.006508|100.2;254020230216:0|0;254620230727:4.15|35;617720230823:1|50;253920230824:0.198982|159.2;552520230825:1.5|60;254020230913:1.5|350;254220230926:0.5|100;254020240215:0|0;254320240530:0.4|140;254820240621:7.5|100;143620240726:5.626513|93.8;254620240729:4|20;234820240730:6.941638|297.5;617720240730:3|50;259720240814:0|400;253920240815:0.4|160;552520240828:0|60;254020240912:1.5|500;180820240926:3|1200;254220240926:0.5|100;254320241022:0.3|270;254320250114:0|0;254020250205:0|0;617720250225:0|0;254520250617:4.5|0;143620250721:9.796485|301.4;254820250725:5.5|50;259720250801:0|200;252020250805:3.1|100;254620250805:3.2|60;617720250805:3.5|50;993320250815:1.001882|100.2;253920250828:0.5|200;552520250828:0|70;254320250902:0.3|170;254220250925:2|50;254020250930:1|400;251520251110:0|50.3;553420260205:0|0;251520260716:0|50.1;254820260722:0|50;234820260804:5|50;254620260810:4.8|120;253920260820:0.6|220;993320260908:0.763056|19.1"


def _peb(c, v):
    """近 60 個月月底的近四季本益比(用當時已公布的財報;虧損或超過 60 倍不列)→ [[年月, 本益比], ...]"""
    f, Q, sh = v["f"], [], 0
    for z in sorted(f):
        y, k = int(z[:4]), z[4:]
        b, p = f.get(f"{y - 1}Q4"), f.get(f"{y - 1}{k}")
        if not f[z][2] or (k != "Q4" and not (b and p)):
            continue
        s1 = f[z][1] / f[z][2]
        sh = s1 if abs(f[z][2]) >= .3 or not sh else sh           # EPS 太小時四捨五入誤差大,沿用前一季股數
        ni = f[z][1] if k == "Q4" else f[z][1] + b[1] - p[1]
        if sh > 0:
            Q.append(({"Q1": f"{y}-05-16", "Q2": f"{y}-08-15", "Q3": f"{y}-11-15", "Q4": f"{y + 1}-04-01"}[k], ni / sh))
    M = {}
    for a in _ld(f"docs/stkh_{c}.json", {}).get("k") or []:
        t = str(a[0])
        M[f"{t[:4]}-{t[4:6]}"] = (f"{t[:4]}-{t[4:6]}-{t[6:]}", a[4])
    for a in v["k"]:
        M[a[0][:7]] = (a[0], a[4])
    ev, o = sorted((_ld(f"docs/stkh_{c}.json", {}).get("e") or []) + (v.get("e") or [])), []
    for m in sorted(M)[-60:]:
        d, px = M[m]
        fa = 1
        for t, q in ev:                                          # 還原股價:之後每次除權息的係數相乘
            fa *= q if t > d else 1
        e = next((e for t, e in reversed(Q) if t <= d), None)
        o.append([m, round(px / e, 2) if e and e > 0 and px / e <= 60 else None, px, round(px * fa, 2)])
    return o


def _div(H, y, codes):
    """近五年股利 {代號: [[除權息日, 現金元, 股票元, 除權息前收盤, 1=已分開], ...]}。上櫃的表本來就分開;上市的表只有合計,有配股的再查證交所明細"""
    num = lambda v: float(re.sub(r"[^0-9.]", "", str(v)) or 0)
    dt = lambda v: (lambda g: f"{int(g[0]) + 1911}-{int(g[1]):02d}-{int(g[2]):02d}")(re.findall(r"\d+", str(v)))
    M = {a[:12]: [float(v) for v in a[13:].split("|")] for a in DSEED.split(";")}
    M.update(_ld(DP, {}))
    o, bad, got = {c: {} for c in codes}, 0, 0
    for yy in range(y - 4, y + 1):
        x = json.loads(urllib.request.urlopen(urllib.request.Request(f"{ZS}stk/xr/{yy}.json", headers={"User-Agent": "Mozilla/5.0"}), timeout=180).read())
        for t in (x.get("otc_div") or {}).get("tables") or []:
            for z in t.get("data") or []:
                c = str(z[1]).strip()
                if c in codes and (num(z[13]) or num(z[14])):
                    o[c][dt(z[0])] = [round(num(z[13]), 4), round(num(z[14]) / 100, 4), num(z[3]), 1]
        for z in (x.get("tw_div") or {}).get("data") or []:
            c = str(z[1]).strip()
            if c not in codes:
                continue
            d = dt(z[0])
            if str(z[6]).strip() == "息":
                o[c][d] = [round(num(z[5]), 4), 0, num(z[3]), 1]
                continue
            k = c + d.replace("-", "")
            if k not in M:
                try:
                    u = f"https://www.twse.com.tw/rwd/zh/exRight/TWT49UDetail?STK_NO={c}&T1={k[4:]}&response=json"
                    j = json.loads(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=30).read())
                    F, V = j["fields"], j["data"][0]
                    M[k] = [num(V[next(i for i, n in enumerate(F) if "現金股利" in n)]), num(V[next(i for i, n in enumerate(F) if "無償配股" in n)])]
                    got += 1
                    time.sleep(2)
                except Exception as e:
                    bad += 1
                    H.say(f"  [house] 股利明細 {k} 失敗:{e!r}"[:160])
            if k not in M:
                o[c][d] = [round(num(z[5]), 4), None, num(z[3]), 0]
            elif M[k][0] or M[k][1]:                               # 兩個都是 0 = 只有現金增資,不是股利
                o[c][d] = [round(M[k][0], 4), round(M[k][1] / 100, 4), num(z[3]), 1]
    json.dump(M, open(DP, "w", encoding="utf-8"), separators=(",", ":"))
    H.say(f"  [house] 股利:{sum(1 for v in o.values() if v)} 家、{sum(len(v) for v in o.values())} 次除權息,新查明細 {got} 筆,失敗 {bad} 筆")
    return {c: [[d, *v[d]] for d in sorted(v)] for c, v in o.items()}


def _days(H, years, codes):
    """日線 {代號: [[日期,開,高,低,收,張,除權息], ...]} 和還原係數 {代號: [[除權息日, 係數], ...]};讀不到的年份回傳在 bad"""
    K, E, bad, pv = {c: [] for c in codes}, {c: [] for c in codes}, [], {}
    for yy in years:
        try:
            try:
                xr = _xr(yy, codes)
            except Exception as e:
                xr = {}
                bad.append(yy)
                H.say(f"  [house] 除權息表 {yy} 失敗:{e!r}"[:200])
            for a in sorted((z for z in _zs(f"stk/{yy}.csv.gz") if z[1][1:] in K and z[5]), key=lambda z: z[0]):      # 上櫃有些日子排在年底,要先照日期排
                c = a[1][1:]
                if True:
                    g = [float(v) if v else None for v in a[2:6]]
                    K[c].append([a[0]] + [v if v is not None else g[3] for v in g] + [round(float(a[6] or 0) / 1000), int(a[9] == "1")])
                    q, p = xr.get((c, a[0])), pv.get(c)
                    if q is None and a[1][0] == "O" and p and p[1] and abs(p[1] / p[0] - 1) > .0015:      # 上櫃:前一天公布的今日參考價
                        q = p[1] / p[0]
                    if q is None and a[9] == "1" and p and abs(g[3] / p[0] - 1) > .2:      # 2011 年以前的減資沒有參考價表,用恢復買賣那天的開盤價估
                        q = K[c][-1][1] / p[0]
                    if q:
                        E[c].append([a[0], round(q, 6)])
                        K[c][-1][6] = 1
                    pv[c] = (g[3], float(a[10] or 0) if len(a) > 10 else 0)
        except Exception as e:
            bad.append(yy)
            H.say(f"  [house] 個股日線 {yy} 失敗:{e!r}"[:200])
    return K, E, bad


def _hist(H, y, codes):
    """2005 年到三年前的日線,每檔一個檔案 docs/stkh_代號.json;一年只重抓一次"""
    ok = lambda c: _ld(f"docs/stkh_{c}.json", {}).get("y") == y - 3
    if all(ok(c) for c in codes):
        return
    K, E, bad = _days(H, range(2005, y - 2), codes)
    if bad:
        H.say(f"  [house] 長期股價缺 {sorted(set(bad))},下次再抓")
        return
    os.makedirs("docs", exist_ok=True)
    for c in codes:
        json.dump({"y": y - 3, "k": [[int(a[0].replace("-", "")), *a[1:]] for a in K[c]], "e": E[c]}, open(f"docs/stkh_{c}.json", "w", encoding="utf-8"), separators=(",", ":"))
    H.say(f"  [house] 長期股價 2005~{y - 3}:{sum(1 for c in codes if K[c])} 家")


def fetch_stk(H):
    """31 家建設、營造公司:近三年日線、月營收、季財報(6/6 網站的資料)+ Google 新聞 → data/house_stk.json"""
    W, old = {**BD, **CT}, _ld(SP, {})
    y, S = datetime.now(TW).year, {c: {"k": [], "m": [], "f": {}, "nw": old.get("s", {}).get(c, {}).get("nw", [])} for c in W}
    K, E, _b = _days(H, (y - 2, y - 1, y), set(W))
    for c in W:
        S[c]["k"], S[c]["e"] = K[c], E[c]
    _hist(H, y, set(W))
    try:
        dv = _div(H, y, set(W))
    except Exception as e:                                       # 失敗就沿用上次的
        dv = {}
        H.say(f"  [house] 股利失敗,沿用上次:{e!r}"[:200])
    for c in W:
        h = _ld(f"docs/stkh_{c}.json", {}).get("k") or []
        S[c]["dv"] = dv.get(c) or (_ld(SP, {}).get("s", {}).get(c, {}).get("dv", []) if not dv else [])
        S[c]["y0"] = int(str(h[0][0])[:4]) if h else int(S[c]["k"][0][0][:4]) if S[c]["k"] else y
    for a in _zs("rev.csv.gz"):
        if a[1][1:] in S and a[0] >= f"{y - 3}":
            S[a[1][1:]]["m"].append([a[0], round(float(a[2] or 0) / 1e5, 2)])
    for a in _zs("fin.csv.gz"):
        if a[1][1:] in S and a[0] >= f"{y - 7}" and a[2] and a[7]:
            S[a[1][1:]]["f"][a[0]] = [round(float(a[2]) / 1e5, 2), round((float(a[6] or 0) or float(a[5] or 0)) / 1e5, 3), float(a[7]), round(float(a[4] or 0) / 1e5, 3), round(float(a[5] or 0) / 1e5, 3)]
    nn = 0
    for c, n in W.items():
        S[c]["n"] = n
        S[c]["pb"], S[c]["g"] = _peb(c, S[c]), "bd" if c in BD else "ct"
        S[c]["m"].sort()
        try:
            v = _news(f'"{n}" {c}')
            nn += len(v)
            S[c]["nw"] = v or S[c]["nw"]
            time.sleep(1)
        except Exception as e:
            H.say(f"  [house] 新聞 {n} 失敗:{e!r}"[:160])
    if sum(1 for v in S.values() if v["k"]) >= 25:
        try:
            six = _six()
        except Exception as e:
            six = ""
            H.say(f"  [house] 6/6 狀態讀取失敗:{e!r}"[:200])
        json.dump({"d": max(v["k"][-1][0] for v in S.values() if v["k"]), "six": six, "s": S}, open(SP, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
        H.say(f"  [house] 營建股 {sum(1 for v in S.values() if v['k'])} 家:日線到 {max(v['k'][-1][0] for v in S.values() if v['k'])},新聞 {nn} 則")
    else:
        H.say("  [house] 營建股日線不足,沿用上次資料")


def _core(p, op, ni):
    """本業稅後淨利(歸屬母公司)的估計:營業利益 × (1 - 20% 稅) × 母公司占比;剩下的當業外(用虧損扣抵而少繳的稅也會算在裡面)"""
    return op * .8 * (min(1, p / ni) if ni > 0 and p > 0 else 1)


def _fin(S):
    """股數、淨利率、近四季 → 估算用。淨利率 = 公司近三年和同業中位數各半(回測誤差最小)"""
    o = {}
    for c, v in S.items():
        f = v["f"]
        q = sorted(f)
        if not q or not f[q[-1]][2]:
            continue
        y, k = int(q[-1][:4]), q[-1][4:]
        l, b, p = f[q[-1]], f.get(f"{y - 1}Q4"), f.get(f"{y - 1}{k}")
        yr = [f[z] for z in (f"{y - 3}Q4", f"{y - 2}Q4", f"{y - 1}Q4") if z in f][-2:] + ([l] if k != "Q4" else [])
        lt = [l[i] + b[i] - p[i] for i in (0, 1, 3, 4)] if k != "Q4" and b and p else [l[0], l[1], l[3], l[4]]
        sh = l[1] / l[2]
        ae = [x for x in ((z, f[z][2]) for z in q if z.endswith("Q4"))][-1:]
        qs = []
        for z in q[-5:]:
            pz = f.get(z[:4] + f"Q{int(z[5]) - 1}") if z[5] != "1" else [0] * 5
            if pz:
                g = [f[z][i] - pz[i] for i in range(5)]
                qs.append([z, round(g[1], 2), round(g[1] / sh, 2), round((g[1] - _core(g[1], g[3], g[4])) / sh, 2)])
        if sh <= 0 or sum(x[0] for x in yr) <= 0:
            continue
        px = v["k"][-1][4] if v["k"] else None
        o[c] = {"sh": round(sh, 2), "own": round(sum(x[1] for x in yr) / sum(x[0] for x in yr) * 100, 1), "lr": round(lt[0], 1), "ln": round(lt[1], 2), "ltm": round(lt[1] / sh, 2),
                "ey": ae[0][0][:4] if ae else "", "e25": ae[0][1] if ae else None, "eb": b[2] if b else None, "q": q[-1], "qs": qs, "px": px, "pe": round(px / (lt[1] / sh), 1) if px and lt[1] > 0 else None,
                "xe": round((lt[1] - _core(lt[1], lt[2], lt[3])) / sh, 2), "ce": round(_core(lt[1], lt[2], lt[3]) / sh, 2), "xm": round(sum(x[1] - _core(x[1], x[3], x[4]) for x in yr) / sum(x[0] for x in yr) * 100, 2), "am": round(sum(x[4] * x[5] for x in v["k"][-60:]) / max(1, len(v["k"][-60:])) / 1000, 1), "r12": round(sum(x[1] for x in v["m"][-12:]), 1)}
    ind = statistics.median([o[c]["own"] for c in BD if c in o]) if any(c in o for c in BD) else 19
    for v in o.values():                                      # 業外占近四季 EPS 四分之一以上 → 提醒
        v["xo"] = int(v["ltm"] > 0 and v["xe"] / v["ltm"] >= .25)
        v["cpe"] = round(v["px"] / v["ce"], 1) if v["px"] and v["ce"] > 0 else None
    for c in o:
        o[c]["m"] = round((o[c]["own"] + ind) / 2, 1)
    return o, round(ind, 1)


def fetch(H, limit=1500):
    try:
        fetch_stk(H)
    except Exception as e:
        H.say(f"  [house] 營建股資料失敗,沿用上次:{e!r}"[:240])
    fetch_lic(H, limit)


def fetch_lic(H, limit=1500):
    """逐月抓使用執照。抓過的月份不重抓,最近三個月每次重抓;最近的月份先抓,時間到就存檔下次再接"""
    case, J = _ld(os.path.join("data", "house_case.json"), {}), _ld(P, {})
    J.setdefault("m", {}), J.setdefault("p", {}), J.setdefault("ok", {})
    now, t0 = datetime.now(TW), time.time()
    L, y, m = [], now.year, now.month
    while (y, m) >= FIRST:
        L.append((y, m))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    for ci, (c, host) in enumerate(HOST.items()):
        M, bad, new, cnt, shown = J["m"].setdefault(c, {}), 0, 0, 0, False
        for i, (y, m) in enumerate(L):
            k = f"{y}-{m:02d}"
            if i > 2 and k in M:
                continue
            if time.time() - t0 > limit * (ci + 1) / len(HOST):
                H.say(f"  [house] 使照 {c}:這次時間用完,剩下月份下次再抓")
                break
            try:
                items, st = [], 1
                while st < 3000:
                    a = _q(host, {"執照類別": "使用執照", "發照日期": f"{y - 1911:03d}年{m:02d}月"}, st)
                    items += a
                    if len(a) < 100:
                        break
                    st += 100
                    time.sleep(.3)
            except Exception as e:
                bad += 1
                H.say(f"  [house] 使照 {c} {k} 失敗:{e!r}"[:240])
                if bad >= 3:
                    H.say(f"  [house] 使照 {c}:連續失敗,先跳過")
                    break
                time.sleep(3)
                continue
            bad = 0
            if items and not shown:
                shown = True
                H.say(f"  [house] 使照 {c} 樣本:{json.dumps(items[0], ensure_ascii=False)[:900]}")
            z = [x for x in items if _date(x.get("發照日期"))[:7] == k]
            if items and not z:
                H.say(f"  [house] 使照 {c} {k}:{len(items)} 筆,但發照日期看不懂或不是這個月 {items[0].get('發照日期')!r},不採用")
                continue
            new += _match(z, case.get(c, []), H, J["p"], c)
            cnt += len(z)
            if z or i > 2:
                M[k] = len(z)
            time.sleep(.3)
        if M and any(M.values()) and bad < 3:
            J["ok"][c] = now.strftime("%Y-%m-%d")
        ol = [r for r in case.get(c, []) if r[4] < f"{now.year - 4}-{now.month:02d}"]
        H.say(f"  [house] 使照 {c}:讀到 {cnt} 張,新對上 {new} 案;已抓 {len(M)}/{len(L)} 個月;備查滿 4 年的 {len(ol)} 案有 {sum(H._uid(c, r) in J['p'] for r in ol)} 案對上")
        json.dump(J, open(P, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))


def _mon(a, b):
    return (int(b[:4]) - int(a[:4])) * 12 + int(b[5:7]) - int(a[5:7])


def _median(ev):
    """Kaplan-Meier 中位數:[(月數, 是否已取得使照)];還沒完工的案子也算進分母,才不會低估時間"""
    S, n = 1.0, len(ev)
    for t in sorted({t for t, e in ev if e}):
        S *= 1 - sum(1 for a, e in ev if e and a == t) / max(1, sum(1 for a, _ in ev if a >= t))
        if S <= .5:
            return t
    return None


def render(H):
    """→ docs/pipeline.html、docs/lic.json;回傳首頁用的摘要文字"""
    cp = next((p for p in ("pipeline.csv", "data/pipeline.csv") if os.path.exists(p)), "")      # 放最外層或 data 資料夾都可以
    if not cp:
        return ""
    case, J = _ld(os.path.join("data", "house_case.json"), {}), _ld(P, {})
    lic, ok, now = J.get("p", {}), J.get("ok", {}), datetime.now(TW).strftime("%Y-%m-%d")
    f = lambda v: float(v) if v not in ("", None) else None
    D = []
    TT, SK = [], _ld(SP, {"d": "", "s": {}})
    FN, ind = _fin(SK["s"])
    for r in csv.DictReader(open(cp, encoding="utf-8-sig")):
        t = r["預計完工或使照"]
        if r["案名"] == "〔財務〕":
            continue
        if r["案名"] == "〔全年合計〕":                          # 公司公布的整年完工金額
            TT.append([r["公司"], int(t[:4]), float(r["總銷億元"]), r["備註"], r["代號"]])
            continue
        q, y = re.match(r"(20\d\d)Q(\d)", t), re.search(r"20\d\d", t)
        yy = int(y.group()) if y else 0
        s = 20260 if re.search("已取得|已完工|起交屋|2026 年完工", t) else 20271 if "延到 2027Q1" in t else int(q[1] + q[2]) if q else yy * 10 + 5 if yy else 20285
        o = {"co": r["公司"], "code": r["代號"], "n": r["案名"], "city": r["縣市"], "area": r["行政區"], "hh": int(r["戶數"]) if r["戶數"] else None, "rec": r["預售備查日"],
             "road": r["街道"], "geo": [f(r["緯度"]), f(r["經度"]), 1] if r["緯度"] else None, "amt": f(r["總銷億元"]), "lo": f(r["銷售率低%"]), "hi": f(r["銷售率高%"]),
             "fin": t, "s": s, "inc": r["預計入帳"], "note": r["備註"], "src": r["來源"], "sd": r["來源日期"]}
        if o["rec"]:
            z = [x for x in case.get(o["city"], []) if x[0] == o["area"] and x[4] == o["rec"] and (x[3] or None) == o["hh"]]
            if len(z) == 1 and H._uid(o["city"], z[0]) in lic:
                o["lic"] = lic[H._uid(o["city"], z[0])][0]
        h = re.match(r"(20\d\d)/(\d\d) 已取得", t)                 # 還沒接使照的縣市:在 pipeline.csv 寫「2027/03 已取得使照」也算數
        if h and "lic" not in o:
            o["lic"] = f"{h[1]}-{h[2]}"
        D.append(o)
    Z, W, ev, TB = [], [], {}, ""
    for c in HOST:
        if c not in ok:
            TB += f"<tr><td class=l>{c}<td class=l colspan=4>還沒抓到資料"
            continue
        ms = [k for k in J["m"][c]]
        full = len(ms) >= (int(now[:4]) - FIRST[0]) * 12 + int(now[5:7]) - FIRST[1]
        E = []
        for r in case.get(c, []):
            u, a = H._uid(c, r), _mon(r[4], now)
            g = lic.get(u)
            E.append((_mon(r[4], g[0]), 1) if g else (a, 0))
        md = _median(E) if full else None
        n1 = sum(e for _, e in E)
        TB += f"<tr><td class=l>{c}<td>{len(E):,}<td>{n1:,}<td>{str(md) + ' 個月' if md else '—'}<td class=l>{ok[c].replace('-', '/')}" + ("" if full else f"<small>歷史補抓中 {len(ms)} 個月</small>")
        for r in case.get(c, []):
            u = H._uid(c, r)
            row = [H._name(c, r[1]), c, r[0], r[3], H._builder(r[2])]
            if u in lic:
                Z.append(row + [lic[u][0], _mon(r[4], lic[u][0])])
            elif md and _mon(r[4], now) >= md and (r[3] or 0) >= 50:
                W.append(row + [r[4], _mon(r[4], now)])
    y1 = f"{int(now[:4]) - 1}{now[4:]}"
    Z = sorted((z for z in Z if z[5] >= y1), key=lambda z: z[5], reverse=True)
    if ok:
        LT = ("<table class=y style='margin-top:8px'><thead><tr><th class=l>縣市<th>備查建案<th>已拿到使照<th>一半的案子花<th class=l>更新到</tr></thead><tbody>" + TB + "</table>"
              "<div class=s>「一半的案子花」= 從預售備查到拿到使照,一半的案子在這個時間內完成(還沒完工的也算在內)。</div>"
              "<div class=f style='margin-top:8px'><input id=lq placeholder='搜尋案名、建商、行政區'><select id=lci></select></div>"
              f"<details open><summary>✅ 近一年拿到使照</summary><div id=lz></div></details>"
              + (f"<details><summary>⏳ 備查已超過當地一半案子的時間,還沒對到使照(50 戶以上)</summary><div class=s>可能快完工、可能延誤,也可能是地號合併後對不上,要再查證。</div><div id=lw></div></details>" if W else ""))
    else:
        LT = "<div class=s style='background:#fff4e0;border-radius:8px;padding:8px 10px;margin-top:8px'>⏳ 使照資料還沒抓到,下次更新後會出現在這裡。</div>"
    js = lambda x: json.dumps(x, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    pg = PAGE
    for k, v in (("@@CD@@", max(o["sd"] for o in D).replace("-", "/")), ("@@LS@@", "使用執照更新 " + (max(ok.values()).replace("-", "/") if ok else "尚未取得") + "・網頁產生 " + now.replace("-", "/")),
                 ("@@LT@@", LT), ("@@X@@", js({"c": [c for c in HOST if c in ok], "z": Z, "w": W}) if ok else "null"), ("@@TT@@", js(TT)), ("@@FN@@", js({c: v for c, v in FN.items() if c in BD})), ("@@IND@@", str(ind)), ("@@CT@@", js([[c, n, FN.get(c), OH.get(c)] for c, n in CT.items()])), ("@@SD@@", SK["d"].replace("-", "/") or "尚未取得"), ("@@PX@@", js({c: [v["k"][-1][4], None if v["k"][-1][6] or len(v["k"]) < 2 else round((v["k"][-1][4] / v["k"][-2][4] - 1) * 100, 2), v["k"][-1][0][5:].replace("-", "/")] for c, v in SK["s"].items() if v["k"]})), ("@@SI@@", js([c for c, v in SK["s"].items() if v["k"]])), ("@@OK@@", js([c for c in HOST if c in ok])), ("@@NQ@@", str(int(now[:4]) * 4 + (int(now[5:7]) + 2) // 3)),
                 ("@@NY@@", str(int(now[:4]) + (now[5:7] == "12"))), ("@@D@@", js(D))):
        pg = pg.replace(k, v)
    os.makedirs("docs", exist_ok=True)
    open("docs/pipeline.html", "w", encoding="utf-8").write(pg)
    json.dump({k: v[0] for k, v in lic.items()}, open("docs/lic.json", "w", encoding="utf-8"), separators=(",", ":"))
    for c, v in SK["s"].items():
        if v["k"]:
            json.dump({**v, "fn": FN.get(c), "d": SK["d"]}, open(f"docs/stk_{c}.json", "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    J2 = _lamp_mem(_lamp(D, TT, FN, SK["d"]), FN) if SK["d"] else _lamp(D, TT, FN, SK["d"])
    json.dump(J2, open("docs/lamp.json", "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    pg = open("docs/pipeline.html", encoding="utf-8").read().replace("@@LAMP@@", _lamp_html(J2, False))
    open("docs/pipeline.html", "w", encoding="utf-8").write(pg)
    H.PIPE_LAMP = _lamp_html(J2, True)
    H.say(f"  [house] 營建股買點燈:建設 {[z[1] for z in J2['bd']]} 營造 {[z[1] for z in J2['ct']]} 6/6 {J2['six'] or '讀不到'}")
    nx = [o for o in D if o["s"] < 20280]
    H.say(f"  [house] 寫出 docs/pipeline.html:{len(D)} 案,使照對上 {sum(1 for o in D if o.get('lic'))} 案;四縣市近一年使照 {len(Z)} 案、待查 {len(W)} 案")
    return f"上市櫃建商 {len(nx)} 案 2027 年完工或交屋" + (f";四縣市近一年 {len(Z)} 個建案拿到使照" if ok else "")


PAGE = r'''<!doctype html><html lang=zh-Hant><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>即將完工建案資料庫</title><style>
*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:#1d2733;font:15px/1.6 system-ui,"Noto Sans TC",sans-serif}main{max-width:1080px;margin:auto;padding:14px 12px 40px}
h1{font-size:21px;margin:0}h2{font-size:16px;margin:0 0 6px}.s{color:#66717f;font-size:12.5px}.c{background:#fff;border:1px solid #dde3ea;border-radius:12px;padding:12px 14px;margin-top:12px}
.k{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}.k div{background:#f4f7fc;border-radius:9px;padding:7px 10px}.k b{display:block;font-size:19px;color:#1a5fb4}
.f{display:flex;flex-wrap:wrap;gap:7px;margin-bottom:8px}.f input,.f select{font:inherit;padding:6px 9px;border:1px solid #c8d1dc;border-radius:8px;background:#fff;min-width:0}.f input{flex:1 1 200px}
table{border-collapse:collapse;width:100%;font-size:13.5px}th,td{padding:6px 7px;border-bottom:1px solid #e8ecf1;text-align:right;vertical-align:top}th{color:#66717f;font-weight:600;font-size:12.5px;white-space:nowrap}th[data-k]{cursor:pointer}th.on{color:#1a5fb4}.l{text-align:left}
tr.r{cursor:pointer}tr.r:hover{background:#f7faff}tr.sel{background:#fff6da!important}tr.x td{background:#fffdf4;text-align:left;font-size:13px}td small{display:block;color:#7a8592}
.b{display:inline-block;padding:0 8px;border-radius:99px;font-size:12px;font-weight:700;white-space:nowrap}.g{background:#dff3e4;color:#1a7f37}.o{background:#fff0d9;color:#a85b00}.n{background:#e9edf3;color:#4a5665}
svg{width:100%;height:auto;display:block}#i{min-height:46px;background:#f4f7fc;border-radius:8px;padding:5px 10px;font-size:13px;margin-top:6px}a{color:#1a5fb4}.y th{white-space:normal}.y th.on::after{content:"↕"}.sk{font:inherit;font-weight:700;border:0;background:none;padding:0;text-align:left;cursor:pointer;color:#1a5fb4;text-decoration:underline;text-decoration-style:dotted;text-underline-offset:3px;white-space:nowrap}.sk small{display:block;color:#66717f;font-weight:600;text-decoration:none}.lk .sk small,.cs .sk small{display:inline;margin-left:5px}#km{position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:50;display:flex;align-items:flex-start;justify-content:center;overflow:auto;padding:10px 6px}#km[hidden]{display:none}.kb{background:#fff;border-radius:12px;width:min(900px,100%);padding:10px 12px;position:relative}.kb h3{margin:0;font-size:18px;padding-right:44px}.kx{position:sticky;top:0;float:right;border:1.5px solid #1a5fb4;background:#fff;color:#1a5fb4;border-radius:8px;font-size:16px;padding:2px 11px;cursor:pointer;z-index:2}#kv text,#pbs text{font-size:12px!important}#kpb{margin:6px 0 10px}.pbn{background:#f4f7fc;border-radius:8px;padding:7px 10px;font-size:13px}.pbh{border-radius:8px;padding:6px 12px;font-size:13px}.pbh b{font-size:19px;margin-right:10px}.pbg{display:grid;grid-template-columns:repeat(5,1fr);gap:4px;margin:6px 0}.pbg div{border-radius:7px;padding:5px 2px;text-align:center;border:2px solid transparent}.pbg .on{border-color:currentColor}.pbg b{display:block;font-size:15px}.pbg small{display:block;font-size:11px}@media(max-width:640px){.pbg b{font-size:12.5px}.pbg small{font-size:10px}}#kpb .lbt{font-size:13px;line-height:1.6;margin:6px 0}#kpb .lbt summary{cursor:pointer;color:#1a5fb4;font-weight:700}#kpb table{border-collapse:collapse;font-size:12.5px;white-space:nowrap;margin:6px 0}#kpb th,#kpb td{padding:4px 8px;border-bottom:1px solid #e8ecf1;text-align:right}@media(max-width:640px){#kt{min-height:64px!important}}#k [data-q]{cursor:pointer;border:1.5px solid transparent}#k [data-q]:hover,#k .on{border-color:#1a5fb4}#k .on{background:#e3edfb}#k small{display:block;color:#1a5fb4;font-size:11.5px;margin-top:1px}#kq[hidden]{display:none}#kq u{text-underline-offset:3px}.mb{font:inherit;font-size:13.5px;border:1px solid #1a5fb4;background:#fff;color:#1a5fb4;border-radius:8px;padding:5px 14px;margin-top:8px;cursor:pointer}.dvw{background:#fdecea;border:1px solid #e6a39b;color:#a3271a;border-radius:8px;padding:6px 10px;font-size:13px;font-weight:700;margin:6px 0}#kdv .lbt{font-size:13px;line-height:1.6;margin:6px 0}#kdv .lbt summary{cursor:pointer;color:#1a5fb4;font-weight:700}@media(max-width:640px){.dvt div:nth-child(3){grid-column:1/-1}}.dvt{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:6px;margin:6px 0}.dvt div{background:#fff8e6;border:1px solid #ecd9a0;border-radius:8px;padding:5px 10px}.dvt b{display:block;font-size:19px;color:#a85b00}.dvt small{display:block;font-size:11.5px;color:#66717f}.dvb{width:100%;border-collapse:collapse;font-size:14px;white-space:nowrap}.dvb th,.dvb td{padding:6px 8px;border-bottom:1px solid #e8ecf1;text-align:right}.dvb th:first-child,.dvb td:first-child{text-align:left}.dvb th{cursor:pointer;color:#48566a;font-size:12.5px}.dvb tbody tr{cursor:pointer}.dvb tr.sel td{background:#fff2c9}@media(max-width:640px){.dvb{font-size:12.5px}.dvb th{font-size:11px}.dvb th,.dvb td{padding:6px 3px}}.xw{position:sticky;left:4px;max-width:calc(100vw - 56px);white-space:normal}.y2{margin:6px 0 0!important}.y2 button{font-size:12.5px!important;padding:3px 10px!important}.kt{min-height:42px;background:#f4f7fc;border-radius:8px;padding:4px 8px;font-size:12.5px;margin:6px 0;line-height:1.45}.kg{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin:8px 0}.kg div{background:#f4f7fc;border-radius:8px;padding:5px 8px;font-size:14px;font-weight:700}.kg small{display:block;color:#66717f;font-weight:400;font-size:11.5px}.kn a{display:block;padding:6px 0;border-bottom:1px solid #e8ecf1;text-decoration:none;color:#1d2733;font-size:14px}.kn small{color:#7a8592}@media(max-width:640px){.kg{grid-template-columns:1fr 1fr}}.al{background:#fff5f5;border:2.5px solid #e60000;border-radius:14px;padding:0 0 10px;overflow:hidden;margin-top:12px}.alh{background:#e60000;color:#fff;font-size:18px;font-weight:800;padding:9px 14px;display:flex;align-items:center;gap:9px}.dot{display:inline-block;flex:none;width:12px;height:12px;border-radius:50%;background:#bbb;margin-right:5px}.alh .dot{width:14px;height:14px;background:#fff;margin:0;animation:bl 1.2s infinite}@keyframes bl{50%{opacity:.25}}@media(prefers-reduced-motion:reduce){.alh .dot{animation:none}}.als{font-size:13px;padding:8px 14px 0;color:#8a1010}.alo{background:#eef0f3;color:#555;border-radius:14px;font-size:12.5px;padding:7px 12px;line-height:1.5;margin-top:12px}.half{background:#fff4e5;color:#6b4300;border:1.5px solid #ef9b3a}.half .dot{background:#ef7d00}.lsb{padding:8px 14px 0;font-size:14px}.lsw{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}.lsn{font-size:12px;color:#777;line-height:1.5}.lsw .lsk{display:block;border:1.5px solid #e60000;background:#fff;color:#c00000;border-radius:9px;padding:4px 10px;font-size:15.5px;font-weight:800;text-decoration:none;white-space:nowrap;line-height:1.35}.lsw .lsk small{display:block;font-size:11.5px;font-weight:500;color:#666;margin:0}.half .lsk{border-color:#ef7d00;color:#a85b00}@media(max-width:640px){#ct{padding:12px 6px}#ct .sm td,#ct .sm th{padding:5px 2px!important}#ct .sm .t{font-size:13px}}.yt{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px}.yt button{font:inherit;font-weight:700;border:1.5px solid #1a5fb4;background:#fff;color:#1a5fb4;border-radius:99px;padding:3px 16px;cursor:pointer}.yt .on{background:#1a5fb4;color:#fff}.sm td{white-space:nowrap}.sm .t{font-weight:800;font-size:15px}.sm .g1{color:#1a7f37;font-weight:700;display:block}.sm .o1{color:#a85b00;display:block}.sm tfoot td{font-weight:800;background:#f4f7fc}.bx{display:flex;height:6px;border-radius:3px;overflow:hidden;margin-top:3px;min-width:0}.bx i{display:block;height:6px}.sm tr.x td{white-space:normal}.lk{display:flex;gap:4px 14px;flex-wrap:wrap}@media(max-width:640px){.sm td,.sm th{padding:5px 3px!important;font-size:12px}.sm .t{font-size:13.5px}.sm td small{font-size:10.5px}}@media(max-width:350px){.sm td,.sm th{padding:5px 1px!important;font-size:11px}#sm{padding:10px 6px}}.mo{font:inherit;font-size:13px;margin-top:6px;border:1px solid #1a5fb4;color:#1a5fb4;background:#fff;border-radius:8px;padding:3px 12px;cursor:pointer}details>summary{cursor:pointer;font-weight:700;color:#1a5fb4;margin-top:10px}.bar{cursor:pointer}
@media(max-width:640px){svg text{font-size:25px}.k{grid-template-columns:1fr 1fr}.cs thead{display:none}.cs,.cs tbody,.cs tr,.cs td{display:block;width:auto}.cs tr.r{display:grid;grid-template-columns:1fr 1fr;gap:2px 10px;border:1px solid #dde5f2;border-radius:10px;padding:8px 10px;margin:7px 0}.cs tr.r td{border:0;padding:0;text-align:left}.cs tr.r td:first-child{grid-column:1/-1}.cs tr.r td[data-l]:before{content:attr(data-l);display:block;font-size:11px;color:#7a8592}.cs tr.x td{border:1px solid #f0d48a;border-radius:10px}.y{font-size:12.5px}.y td,.y th{padding:5px 4px}}
.g6{background:#eaf7ef;border:1px solid #b9e0c7;border-radius:8px;padding:7px 10px;margin:6px 0;font-size:13.5px}.g6 button{border:1.5px solid #2e9e5b;color:#1a7f37;background:#fff;border-radius:999px;padding:3px 12px;font-weight:700;margin-left:4px;cursor:pointer;font-size:13px}</style></head><body><main><h1>🏗 即將完工建案資料庫 <a href="house.html" style="font-size:14px;font-weight:600;white-space:nowrap">← 回房市儀表板</a></h1><div class=s>資料來自各公司 2026 年 11~12 月法說會(另有註明者除外),行政區、戶數、備查日來自政府預售屋備查檔。整理日 @@CD@@<br>@@LS@@</div>
@@LAMP@@<div class="c k" id=k></div>
<div class=c id=sm><h2>🏢 各公司完工金額(億元)</h2><div class=yt id=yt></div><div id=st></div><div class=s id=sn></div></div>
<div class=c id=ep><h2>💰 完工案估計貢獻:稅後淨利與 EPS <span class="b o">估算</span></h2><div class=s>年度跟著上面切換。大字是 EPS(元),小字是稅後淨利(億)。只算完工案,<b>不是公司全年 EPS</b>。點公司看怎麼算。</div><div id=et></div><div class=s id=en></div></div>
<div class=c id=bw><h2>⏰ 營建股什麼時候買比較好</h2><div id=bs></div>
<details><summary>📊 建設公司回測</summary><div style="overflow-x:auto"><table class=y><thead><tr><th class=l>什麼時候買 → 賣<th>筆數<th>平均<th>勝率<th>賺賠比<th>最差一成<th>前段<th>後段</tr></thead><tbody>
<tr><td class=l><b>高峰年前一年 10 月底 → 當年 6 月底</b><td>76<td>+19.4%<td>68%<td>4.02<td>−13%<td>+13.0%・64%<td>+26.2%・73%
<tr><td class=l><b>高峰年 1 月底 → 6 月底</b><td>72<td>+14.9%<td>71%<td>3.36<td>−8%<td>+10.0%・62%<td>+17.7%・76%
<tr><td class=l>高峰年 6 月底 → 12 月底<td>83<td>+7.8%<td>67%<td>1.47<td>−15%<td>+7.3%・67%<td>+8.1%・68%
<tr><td class=l>高峰年結束後 12 月底 → 6 月底<td>81<td>+5.2%<td>46%<td>1.95<td>−24%<td>+5.1%・60%<td>+5.2%・39%
<tr><td class=l>不是高峰年 10 月底 → 6 月底<td>371<td>+6.2%<td>53%<td>1.71<td>−22%<td>+2.1%・53%<td>+11.0%・53%
<tr><td class=l>不管高峰 4 月底 → 10 月底<td>692<td>−1.0%<td>45%<td>1.09<td>−24%<td>+0.5%・46%<td>−2.8%・43%
<tr><td class=l>本益比低於 6 倍才買,抱 6 個月<td>243<td>−2.6%<td>42%<td>0.95<td>−23%<td>−3.2%・42%<td>−1.6%・41%
<tr><td class=l>對照:每個月底都買,抱 6 個月<td>7,990<td>+3.7%<td>50%<td>1.47<td>−25%<td>+3.1%・49%<td>+4.7%・51%</table></div>
<div class=s>高峰年 = 全年營收是前一年 1.5 倍以上(2014~2025)。<b>這是事後才確定的</b>,實際上只能用公司說的完工量先猜,而完工常延後,所以真實效果會比表上差。</div></details>
<details><summary>📊 營造公司回測</summary><div style="overflow-x:auto"><table class=y><thead><tr><th class=l>什麼時候買 → 賣<th>筆數<th>平均<th>勝率<th>賺賠比<th>最差一成<th>前段<th>後段</tr></thead><tbody>
<tr><td class=l><b>本益比 13 倍以下、近四季 EPS 比去年高,抱 12 個月</b><td>121<td>+19.6%<td>74%<td>2.23<td>−13%<td>+5.1%・57%<td>+27.8%・84%
<tr><td class=l><b>9 月底 → 隔年 3 月底</b><td>138<td>+11.7%<td>71%<td>2.11<td>−12%<td>+6.4%・65%<td>+19.7%・80%
<tr><td class=l>近 3 月營收年增首次超過 50%,抱 12 個月<td>40<td>+22.2%<td>65%<td>4.64<td>−13%<td>+9.0%・61%<td>+40.1%・71%
<tr><td class=l>4 月底 → 10 月底<td>147<td>+1.9%<td>45%<td>1.57<td>−20%<td>−1.4%・43%<td>+6.1%・48%
<tr><td class=l>對照:每個月底都買,抱 12 個月<td>1,630<td>+14.3%<td>60%<td>2.19<td>−22%<td>+6.9%・54%<td>+25.9%・70%</table></div></details>
<div class=s>扣成本 0.47%,含除權息(上市股除權息日用當天開盤到收盤計算)。前段到 2019 年、後段從 2020 年起。只含現在還在交易的股票,近 60 日成交額太小的不算。同一年的股票常一起漲跌,實際獨立樣本比筆數少。以上是歷史統計/回測,不是投資建議。</div></div>
<div class=c id=ct><h2>👷 營造公司:稅後淨利與 EPS <span class="b o">估算</span></h2><div class=s>營造公司照施工進度認列,沒有「完工才入帳」,所以改看在手工程和近四季獲利。點名稱看 K 線,點其他地方看細節。</div><div id=cb></div><div class=s id=cn></div></div>
<div class=c><h2><span id=vy></span> 年各季案數</h2><div class=s>點長條看是哪些案子,年度跟著上面切換</div><svg id=v viewBox="0 -12 720 202"></svg><div id=i>👆 點一根長條</div></div>
<div class=c><h2>個案清單</h2><div class=f><input id=q placeholder="搜尋案名、公司、代號、縣市、行政區"><select id=co></select><select id=ci></select><select id=pe></select></div><div class=s id=n></div>
<table class=cs><thead><tr><th class=l data-k=n>案名<th class=l data-k=co>公司<th class=l data-k=city>位置<th data-k=hh>戶數<th data-k=amt>總銷(億)<th data-k=lo>銷售率<th class=l data-k=s>完工/使照<th class=l>入帳</tr></thead><tbody id=t></tbody></table></div>
<div class=c id=lc><h2>🏛 使用執照自動追蹤:台中、桃園、高雄、新竹市</h2><div class=s>拿政府核發的使用執照,用基地地號比對每一個預售備查建案。拿到使照才算真的蓋好。</div>@@LT@@</div>
<div class=c><h2>⚠️ 時程常常延後</h2><table class=y><thead><tr><th class=l>公司・年度<th class=l>預估怎麼變</tr></thead><tbody><tr><td class=l>愛山林 2026 年交屋<td class=l>240 億 → 160 億 → <b>103 億</b><tr><td class=l>華固 2027 年完工<td class=l>457 億(2024/11)→ <b>205 億</b><tr><td class=l>興富發 2027 年完工<td class=l>743 億 → <b>686 億</b><tr><td class=l>遠雄 2027 年完工<td class=l>322 億 → <b>299 億</b></table><div class=s>所以資料庫要保留每次法說的舊數字,才看得出誰準、誰常延。</div></div>
<div class=c><h2>怎麼看</h2><div class=s style="font-size:13.5px"><b>總銷不等於營收。</b>要再乘上銷售率和公司分回比例,還要扣掉跨年交屋的部分。<br><b>空白代表沒公布</b>,沒有自己估。<br><b>從預售備查到取得使照</b>,清單裡 5 個已知案例要 24~47 個月,差很多,所以不能只用備查日推完工日。<br>使照比對用備查時填的第一筆地號,地號合併、分割過的案子可能對不上,<b>沒打勾不代表一定還沒完工</b>。<br>歷史與公開資料整理,不是投資建議。</div></div>
</main><div id=km hidden><div class=kb role=dialog aria-modal=true><button type=button class=kx aria-label=關閉>✕</button><div id=kz></div></div></div><script>const D=@@D@@,PX=@@PX@@,sk2=(c,n)=>sk(c,n).replace("</small>",(PX[c]?"・"+PX[c][0]+" 元("+PX[c][2]+")":"")+"</small>");const sk=(c,n)=>"<button type=button class=sk data-k='"+c+"'>"+E(n)+"<small>"+c+"</small></button>";const $=i=>document.getElementById(i),E=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const P=D.filter(o=>o.s<20280),rt=o=>o.lo==null?"—":o.lo==o.hi?o.lo+"%":o.lo+"~"+o.hi+"%";
const KQ=[];$("k").innerHTML=[["2027 完工或交屋",P.length+" 案",P],["已取得使照或交屋中",P.filter(o=>o.s==20260||o.lic).length+" 案",P.filter(o=>o.s==20260||o.lic)],["對上政府備查",D.filter(o=>o.rec).length+" / "+D.length+" 案",D.filter(o=>o.rec),D.filter(o=>!o.rec),"沒對上"],["有公布總銷",D.filter(o=>o.amt).length+" / "+D.length+" 案",D.filter(o=>o.amt),D.filter(o=>!o.amt),"沒公布"]].map((x,i)=>{KQ.push(x);return "<div role=button tabindex=0 data-q="+i+" title='點一下看案名'><span class=s>"+x[0]+"</span><b>"+x[1]+"</b><small>看清單 ›</small></div>"}).join("");
{let q=null,z=0,al=0,sk_=null,sa=-1;const o=document.createElement("div");o.className="c";o.id="kq";o.hidden=true;$("k").after(o);const f=()=>{document.querySelectorAll("#k [data-q]").forEach(e=>e.classList.toggle("on",+e.dataset.q===q));o.hidden=q==null;if(q==null)return;const x=KQ[q],vv={n:a=>a.n,co:a=>a.co,city:a=>a.city+a.area,hh:a=>a.hh||0,amt:a=>a.amt||0,s:a=>a.lic?a.lic.replaceAll("-",""):""+a.s}[sk_||"amt"],L=[...(z?x[3]:x[2])].sort((a,b)=>{const u=vv(a),v=vv(b);return sa*(typeof u=="number"?u-v:u.localeCompare(v,"zh-Hant"))}),sh=al?L:L.slice(0,10),am=L.reduce((s,a)=>s+(a.amt||0),0),h=L.reduce((s,a)=>s+(a.hh||0),0),na=L.filter(a=>!a.amt).length;
o.innerHTML="<button type=button class=kx data-x=1 aria-label=關閉>✕</button><h2>"+x[0]+(z?"・"+x[4]:"")+"</h2>"+(x[3]?"<div class=yt style='margin:4px 0'><button type=button data-z=0"+(z?"":" class=on")+">"+(q==2?"對上":"有公布")+" "+x[2].length+"</button><button type=button data-z=1"+(z?" class=on":"")+">"+x[4]+" "+x[3].length+"</button></div>":"")+"<div class=s>"+L.length+" 案・"+h.toLocaleString()+" 戶"+(am?"・總銷共 "+n0(am)+" 億"+(na?"("+na+" 案沒公布,沒算進去)":""):"")+"。點案名看細節,點表頭排序。</div><table class=cs><thead><tr>"+[["n","案名",1],["co","公司",1],["city","位置",1],["hh","戶數"],["amt","總銷(億)"],["s","完工/使照",1]].map(a=>"<th"+(a[2]?" class=l":"")+" data-s="+a[0]+">"+a[1]+((sk_||"amt")==a[0]?sa>0?" ▲":" ▼":"")).join("")+"</tr></thead><tbody>"+sh.map(a=>"<tr class=r data-j="+D.indexOf(a)+"><td class=l><b><u>"+E(a.n)+"</u></b><td class=l data-l=公司>"+sk2(a.code,a.co)+"<td class=l data-l=位置>"+E(a.city+a.area)+"<td data-l=戶數>"+(a.hh??"—")+"<td data-l=總銷>"+(a.amt?a.amt+" 億":"—")+"<td class=l data-l=完工>"+E(a.lic?"✅ "+a.lic.replaceAll("-","/")+" 使照":a.fin)).join("")+"</tbody></table>"+(L.length>10?"<button type=button data-m=1 class=mb>"+(al?"收合":"看全部 "+L.length+" 案")+"</button>":"")};
$("k").onclick=e=>{const b=e.target.closest("[data-q]");if(b){const n=+b.dataset.q;q=q===n?null:n;z=0;al=0;f()}};$("k").onkeydown=e=>{if(e.key=="Enter"||e.key==" "){e.preventDefault();e.target.click()}};
o.onclick=e=>{const t=e.target,c=s=>t.closest(s);if(c("a,.sk"))return;if(c("[data-x]")){e.stopPropagation();q=null}else if(c("[data-z]")){z=+c("[data-z]").dataset.z;al=0}else if(c("[data-m]"))al=!al;else if(c("[data-s]")){const k=c("[data-s]").dataset.s;if((sk_||"amt")==k)sa=-sa;else{sk_=k;sa=["hh","amt"].includes(k)?-1:1}}else if(c("[data-j]")){S=+c("[data-j]").dataset.j;$("q").value=$("co").value=$("ci").value="";$("pe").value="c";R();const w=document.querySelector("#t .r.sel");if(w)w.scrollIntoView({block:"center",behavior:"smooth"});return}else return;f()}}
const TT=@@TT@@,NY=@@NY@@,OK=@@OK@@;
/* 每案只算一次:有使照 → 算在使照那一季(綠);沒有 → 算在公司預估那一季(橘) */
const LY=o=>o.lic?[+o.lic.slice(0,4),Math.ceil(+o.lic.slice(5,7)/3),1]:o.s==20260?[2026,+(/^2026Q(\d) 已取得/.exec(o.fin)||[0,0])[1],1]:[Math.floor(o.s/10),o.s%10==5?0:o.s%10,0],PY=o=>o.s==20260?2026:Math.floor(o.s/10);
const PM=Object.values(PX).map(p=>p[2]).sort((a,b)=>(a<"02"&&b>"11")-(b<"02"&&a>"11")||(a<b?-1:1)).pop(),pdt=d=>d?"<small title='股價日期' style='color:"+(d==PM?"#888":"#b35300")+"'>"+d+(d==PM?"":" 後沒成交")+"</small>":"";const psort="style='cursor:pointer'>股價<br><small>漲跌・日期</small>",pc=c=>{const p=PX[c];return "<td>"+(p?"<b>"+p[0]+"</b><small"+(p[1]?" style='color:"+(p[1]>0?"#d9382f":"#1f9d55")+"'":"")+">"+(p[1]==null?"除權息":(p[1]>0?"▲":p[1]<0?"▼":"")+Math.abs(p[1]).toFixed(2)+"%")+"</small>"+pdt(p[2]):"—")},pv=c=>PX[c]?PX[c][0]:null;
const YS=[...new Set(D.map(o=>LY(o)[0]).concat(TT.map(t=>t[1])))].filter(y=>y>=2026&&(y>2026||D.some(o=>LY(o)[0]==2026&&LY(o)[2]))).sort();let Y=YS.includes(NY)&&NY>2026?NY:YS.find(y=>y>2026)||YS[0],SC=null,SK=5,SA=-1;const n0=v=>v>=99.5?Math.round(v).toLocaleString():(+v.toFixed(1)).toString();
function SUM(y){const M={};const g=(c,k)=>M[c]??={co:c,code:k,g:[0,0,0,0,0],p:[0,0,0,0,0],n:[0,0,0,0,0],u:0,L:[],rs:0,tn:"",cr:0};
D.forEach(o=>{const l=LY(o);if(l[0]!=y||y==2026&&!l[2])return;const m=g(o.co,o.code),q=l[1]?l[1]-1:4;m.L.push(o);m.n[q]++;if(o.amt)m[l[2]?"g":"p"][q]+=o.amt;else m.u++});
TT.forEach(t=>{if(t[1]!=y)return;const m=g(t[0],D.find(o=>o.co==t[0])?.code||t[4]),k=D.filter(o=>o.co==t[0]&&PY(o)==y).reduce((a,o)=>a+(o.amt||0),0);m.tt=t[2];m.tn=t[3];m.rs=Math.max(0,Math.round((t[2]-k)*100)/100);m.p[4]+=m.rs});
return Object.values(M).map(m=>{m.gs=m.g.reduce((a,b)=>a+b,0);m.t=m.gs+m.p.reduce((a,b)=>a+b,0);return m})}
function SR(){const L=SUM(Y),v=m=>SK==5?m.t:SK==6?pv(m.code)??-1:m.g[SK]+m.p[SK];L.sort((a,b)=>(v(a)-v(b))*SA||b.t-a.t);const mx=Math.max(...L.map(m=>m.t),1),c=(g,p,n)=>(g?"<span class=g1>✅"+n0(g)+"</span>":"")+(p?"<span class=o1>"+n0(p)+"</span>":"")||(n?"<span class=s style='white-space:normal'>未公布</span>":"<span style='color:#c3cad3'>–</span>");
const G6=D.filter(o=>LY(o)[0]==2026&&LY(o)[2]),h=["Q1","Q2","Q3","Q4",Y>2026?"未分季":"月份未公布"],T=[0,1,2,3,4].map(q=>[L.reduce((a,m)=>a+m.g[q],0),L.reduce((a,m)=>a+m.p[q],0)]),GT=L.reduce((a,m)=>a+m.t,0),GG=L.reduce((a,m)=>a+m.gs,0);
$("yt").innerHTML=YS.map(y=>"<button type=button data-y="+y+(y==Y?" class=on":"")+(y==2026&&y!=Y?" style='border-color:#2e9e5b;color:#1a7f37'":"")+">"+(y==2026?"✅ 2026 已完工":y)+"</button>").join("");$("vy").textContent=Y;
$("st").innerHTML="<div class='s lk'><span style='color:#1a7f37;font-weight:700'>✅ 已拿到使用執照"+(Y==2026?"或已完工":"")+"</span>"+(Y>2026?"<span style='color:#a85b00;font-weight:700'>橘字 預計完工,還沒拿到使照</span>":"")+"<span>點公司看是哪些案子</span></div>"+(Y>2026&&!GG&&G6.length?"<div class=g6>"+Y+" 年目前還沒有案子拿到使照,所以沒有綠字。已經蓋好的 <b>"+G6.length+" 案</b>算在 2026 年 <button type=button data-g6=1>✅ 看這 "+G6.length+" 案</button></div>":"")+"<div style='overflow-x:auto'><table class='y sm'><thead><tr><th class=l>公司<th data-q=6"+(SK==6?" class=on":"")+" "+psort+"<th data-q=5 class='"+(SK==5?"on":"")+"' style='cursor:pointer'>全年合計"+h.map((x,i)=>"<th data-q="+i+" style='cursor:pointer' class='"+(SK==i?"on":"")+"'>"+x).join("")+"</tr></thead><tbody>"+L.map((m,i)=>"<tr class='r"+(SC==m.co?" sel":"")+"' data-c='"+E(m.co)+"'><td class=l>"+sk(m.code,m.co)+pc(m.code)+"<td><span class=t>"+(m.t?n0(m.t):"未公布")+"</span><span class=bx style='width:"+Math.max(6,m.t/mx*100)+"%;margin-left:auto'><i style='width:"+(m.t?m.gs/m.t*100:0)+"%;background:#2e9e5b'></i><i style='flex:1;background:#ef9a3c'></i></span>"+[0,1,2,3,4].map(q=>"<td>"+c(m.g[q],m.p[q],m.n[q])).join("")+"</tr>"+(SC==m.co?DT(m):"")).join("")+"</tbody><tfoot><tr><td class=l>合計<td><td>"+n0(GT)+T.map(t=>"<td>"+c(t[0],t[1],0)).join("")+"</tr></tfoot></table></div>";
const o6=D.filter(o=>o.s==20260&&!(o.lic&&+o.lic.slice(0,4)>=2027));$("ep").hidden=Y==2026;$("sn").innerHTML=Y==2026?"<b>這些案子已經蓋好</b>,多數在 2026 年底到 2027 年交屋才認列營收,點公司看預計入帳時間。「✅」是已拿到使照,或公司說已完工、開始交屋。金額是整案總銷,有些已經認列一部分,<b>不等於 2027 年還會入帳的金額</b>。":"<b>不重複計算:</b>同一案拿到使照後,金額會從橘字移到綠字,並改算在使照核發的那一季。<br><b>未分季:</b>公司只說年度,或公司公布的全年總額扣掉已列出個案後剩下的金額。"+(Y==2027&&o6.length?"<br><b>另有 "+o6.length+" 案在 2026 年已完工、2027 年才交屋</b>,已知總銷 "+n0(o6.reduce((a,o)=>a+(o.amt||0),0))+" 億,不算進 2027 年完工,點上面「✅ 2026 已完工」看。":"")+(Y>=2028?"<br>"+Y+" 年還早,很多公司只公布到總額,越後面越不完整。":"");CH();EP()}
function DT(m){const Q=["","Q1","Q2","Q3","Q4"];return "<tr class=x><td colspan=8><div class=xw>"+m.L.sort((a,b)=>(LY(a)[1]||9)-(LY(b)[1]||9)||(b.amt||0)-(a.amt||0)).map(o=>{const l=LY(o),q=o.s%10,late=!l[2]&&OK.includes(o.city)&&q<5&&q>0&&(Math.floor(o.s/10)*4+q)<@@NQ@@;return (l[2]?"✅ ":"🏗 ")+"<b>"+E(o.n)+"</b> "+(Q[l[1]]||"未分季")+"・"+(o.amt?n0(o.amt)+" 億":"金額未公布")+(o.lic?"・"+o.lic.replaceAll("-","/")+" 使照":l[2]&&o.fin?"・"+E(o.fin):"")+(l[2]&&o.inc?"・<b>入帳 "+E(o.inc)+"</b>":"")+(late?"・<b style='color:#c0392b'>⚠ 已過預計時間,還沒對到使照</b>":"")}).join("<br>")+(m.rs?(m.L.length?"<br>":"")+"➕ 其他沒有逐案金額的部分 "+n0(m.rs)+" 億(公司公布全年 "+n0(m.tt)+" 億)":"")+(m.tn?"<br>📝 "+E(m.tn.replace(/^權益[\d.]+ /,"")):"")+"</div></td></tr>"}
$("yt").onclick=e=>{const b=e.target.closest("button");if(b){Y=+b.dataset.y;SC=null;SR()}};$("st").onclick=e=>{if(e.target.closest("[data-g6]")){Y=2026;SC=null;SR();return}if(e.target.closest(".sk"))return;const h=e.target.closest("th[data-q]"),t=e.target.closest(".r");if(h){const q=+h.dataset.q;if(q==SK)SA=-SA;else{SK=q;SA=-1}SR()}else if(t){SC=SC==t.dataset.c?null:t.dataset.c;SR()}};
const BQ=[[1,"Q1"],[2,"Q2"],[3,"Q3"],[4,"Q4"],[0,"未分季"]],BL=q=>D.filter(o=>LY(o)[0]==Y&&LY(o)[1]==q&&(Y>2026||LY(o)[2]));
function CH(){let s="";const m=Math.max(1,...BQ.map(b=>BL(b[0]).length));BQ.forEach((b,i)=>{const L=BL(b[0]),h=L.length/m*125,k=L.filter(o=>LY(o)[2]).length/m*125,x=30+i*138;s+=`<g class=bar data-s=${b[0]}><rect x=${x-10} y=0 width=128 height=190 fill=transparent /><g class=z><rect x=${x+14} y=${155-h} width=80 height=${h-k} fill="${i<4?"#ef9a3c":"#f3cfa0"}"/><rect x=${x+14} y=${155-k} width=80 height=${k} fill="#2e9e5b"/></g><text x=${x+54} y=${148-h} text-anchor=middle font-size=17 font-weight=700 fill="#1d2733">${L.length} 案</text><text x=${x+54} y=177 text-anchor=middle font-size=15 fill="#66717f">${b[1]}</text></g>`});$("v").innerHTML=s;$("i").innerHTML="👆 點一根長條"}
/* 估算:完工金額 ×(公司權益比例)× 入帳比例(74%,已知銷售率更低就用銷售率)× 淨利率 ÷ 股數;未分季的部分用業界各季營收比重攤 */
const FN=@@FN@@,RZ=.74,RL=.6,RH=.94,SW=[.18,.22,.24,.36];let EK=5,EA=-1,EC=null;
function EP(){const L=SUM(Y).filter(m=>FN[m.code]&&m.t).map(m=>{const f=FN[m.code],w=/^權益([\d.]+)/.exec(m.tn),own=w?+w[1]/m.tt:1,ks=k=>{const b=[0,0,0,0,m.rs*k];m.L.forEach(o=>{if(o.amt)b[(LY(o)[1]||5)-1]+=o.amt*(o.lo==null?k:Math.min(k,(o.lo+o.hi)/200))});return [0,1,2,3].map(q=>(b[q]+b[4]*SW[q])*own*f.m/100)},sm=a=>a.reduce((x,y)=>x+y,0),n=ks(RZ),N=sm(n),un=m.g[4]+m.p[4];return {co:m.co,code:m.code,f,own,t:m.t,un,n,N,e:n.map(v=>v/f.sh),E:N/f.sh,lo:sm(ks(RL))/f.sh,hi:sm(ks(RH))/f.sh,ap:[0,1,2,3].map(q=>un>0),low:m.L.filter(o=>o.amt&&o.lo!=null&&(o.lo+o.hi)/2<74).map(o=>o.n+" "+(o.lo+o.hi)/2+"%")}});
const no=SUM(Y).filter(m=>!m.t||!FN[m.code]).map(m=>m.co+" "+m.code),v=m=>EK==5?m.N:EK==6?m.E:EK==7?m.f.pe:EK==8?m.f.px/m.E:EK==9?m.f.px:m.e[EK],pf=x=>x>=100?"100 以上":x.toFixed(1);L.sort((a,b)=>{const x=v(a),y=v(b);return x==null?1:y==null?-1:(x-y)*EA});const f2=x=>x.toFixed(2),H=["Q1","Q2","Q3","Q4"],on=k=>EK==k?" class=on":"";
$("et").innerHTML="<div style='overflow-x:auto'><table class='y sm'><thead><tr><th class=l>公司<th data-k=9"+on(9)+" "+psort+"<th data-k=6"+on(6)+" style='cursor:pointer'>全年 EPS<th data-k=7"+on(7)+" style='cursor:pointer'>目前<br>本益比<th data-k=8"+on(8)+" style='cursor:pointer'>完工後<br>本益比<th data-k=5"+on(5)+" style='cursor:pointer'>全年淨利"+H.map((h,i)=>"<th data-k="+i+on(i)+" style='cursor:pointer'>"+h).join("")+"</tr></thead><tbody>"+L.map(m=>"<tr class='r"+(EC==m.co?" sel":"")+"' data-c='"+E(m.co)+"'><td class=l>"+sk(m.code,m.co)+pc(m.code)+"<td><span class=t style='color:#1a5fb4'>"+f2(m.E)+"</span><small>"+f2(m.lo)+"~"+f2(m.hi)+"</small><td>"+(m.f.pe==null?"<span style='color:#c0392b'>虧損</span>":pf(m.f.pe))+"<td><span class=t style='color:"+(m.f.pe==null||m.f.px/m.E<m.f.pe?"#1b7a3d":"#b35c00")+"'>"+pf(m.f.px/m.E)+"</span><small>"+(m.f.px/m.hi).toFixed(1)+"~"+(m.f.px/m.lo).toFixed(1)+"</small><td><b>"+m.N.toFixed(1)+"</b><small>億</small>"+m.e.map((x,i)=>"<td>"+(x<.005?"<span style='color:#c3cad3'>–</span>":(m.un?"<span style='color:#7a8592'>≈</span>":"")+f2(x)+"<small>"+m.n[i].toFixed(1)+" 億</small>")).join("")+"</tr>"+(EC==m.co?"<tr class=x><td colspan=10><div class=xw>"+[
"完工金額 "+n0(m.t)+" 億"+(m.own<1?" × 公司權益 "+(m.own*100).toFixed(0)+"%":"")+" × 入帳比例 "+(m.N/(m.f.m/100)/m.t/m.own*100).toFixed(0)+"% = 估計入帳 <b>"+n0(m.N/(m.f.m/100))+" 億</b>"+(m.low.length?"<br>(入帳比例預設 74%;這些案子銷售率較低,用實際銷售率:"+m.low.map(E).join("、")+")":""),
"× 稅後淨利率 "+m.f.m+"%(公司近三年 "+m.f.own+"% 和同業 @@IND@@% 平均)= 淨利 <b>"+m.N.toFixed(1)+" 億</b>",
"÷ "+m.f.sh+" 億股 = EPS <b>"+f2(m.E)+" 元</b>","完工後本益比 = 現價 "+m.f.px+" ÷ "+f2(m.E)+" = <b>"+(m.f.px/m.E).toFixed(1)+" 倍</b>;目前本益比 = 現價 ÷ 近四季 EPS "+m.f.ltm+" = "+(m.f.pe==null?"虧損,沒有本益比":m.f.pe+" 倍"),
m.un?"其中 "+n0(m.un)+" 億沒有季別,用業界比重 18/22/24/36% 攤到四季":"各季都用公司說的完工季",
"對照:"+m.f.ey+" 年 EPS "+m.f.e25+"、近四季 "+m.f.ltm+"(含成屋、營造、代銷等全部業務)。近四季業外約 "+m.f.xe+" 元"+(m.f.xo?" <b style='color:#c0392b'>⚠ 業外占比高,上面用的淨利率可能偏高</b>":"")].join("<br>")+"</div></td></tr>":"")).join("")+"</tbody></table></div>";
$("en").innerHTML="<b>目前本益比</b> = 現價 ÷ 近四季 EPS。<b>完工後本益比</b> = 現價 ÷ "+Y+" 年完工案估計 EPS,下面是範圍。<span style='color:#1b7a3d'>綠色</span>比目前低,<span style='color:#b35c00'>橘色</span>比目前高。完工後的只算完工案,沒算成屋和其他收入,公司還有別的收入時會<b>偏高</b>;<b>建設公司本益比低不等於買點</b>,常常是獲利最高峰。<br>EPS 下面的小字是範圍:過去一半的案例落在入帳比例 60%~94%。<b>≈</b> 代表這家有金額沒公布季別,是用業界各季營收比重攤的。"+(no.length?"<br><b>沒列出:</b>"+no.map(E).join("、")+",金額還沒公布。":"")+"<br><b>用過去資料檢查:</b>2024~2026 年 15 筆「年初說要完工的金額」,最後變成營收的比例中位數 74%,但差很大,最低 12%(長虹 2026)、24%(華建 2026,只算到 11 月),最高 107%。用同樣方法回推 2024~2025 年 6 筆 EPS,平均差 17%,最差高估 43%。<br><b>各季是照完工季算,</b>實際交屋入帳常晚一季,第 4 季完工的常有一部分到隔年。沒有算進成屋、營造、代銷和配股稀釋。<br>估算,不是公司預測,也不是投資建議。"}
$("et").onclick=e=>{if(e.target.closest(".sk"))return;const h=e.target.closest("th[data-k]"),t=e.target.closest(".r");if(h){const k=+h.dataset.k;if(k==EK)EA=-EA;else{EK=k;EA=k==7||k==8?1:-1}EP()}else if(t){EC=EC==t.dataset.c?null:t.dataset.c;EP()}};
const CT=@@CT@@,CW=[.18,.24,.26,.32];let CK=1,CA=-1,CO=null;
function CC(){const L=CT.filter(x=>x[2]).map(([c,n,f,h])=>{const N=(f.ln+f.lr*f.own/100)/2;return {c,n,f,h,N,E:N/f.sh,X:(f.xe+f.lr*f.xm/100/f.sh)/2,yr:h?h[0]/f.lr:null,ok:f.pe&&f.pe<=13&&f.eb!=null&&f.ltm>f.eb&&f.am>=3}}),v=m=>[m.f.pe,m.E,m.N,m.yr,m.E>0?m.f.px/m.E:null,m.f.px][CK];L.sort((a,b)=>{const x=v(a),y=v(b);return x==null?1:y==null?-1:(x-y)*CA});const on=k=>" data-k="+k+(CK==k?" class=on":"")+" style='cursor:pointer'";
$("cb").innerHTML="<div style='overflow-x:auto'><table class='y sm'><thead><tr><th class=l>公司<th"+on(5)+">股價<br><small>漲跌・日期</small><th"+on(1)+">2027 EPS<th"+on(0)+">目前<br>本益比<th"+on(4)+">2027<br>本益比<th"+on(2)+">淨利(億)<th>Q1<th>Q2<th>Q3<th>Q4<th"+on(3)+">在手</tr></thead><tbody>"+L.map(m=>"<tr class='r"+(CO==m.c?" sel":"")+"' data-c='"+m.c+"'><td class=l>"+sk(m.c,m.n)+pc(m.c)+"<td><span class=t style='color:#1a5fb4'>"+m.E.toFixed(2)+"</span>"+(m.X>=.05?"<small"+(m.X/m.E>=.25?" style='color:#c0392b;font-weight:700'":"")+">業外 "+m.X.toFixed(2)+"</small>":"")+"<td>"+(m.f.pe==null?"<span style='color:#c0392b'>虧損</span>":m.f.pe>=100?"100 以上":m.f.pe.toFixed(1))+"<td><span class=t style='color:"+(m.f.pe==null||m.f.px/m.E<m.f.pe?"#1b7a3d":"#b35c00")+"'>"+(m.E>0?m.f.px/m.E>=100?"100 以上":(m.f.px/m.E).toFixed(1):"—")+"</span><td><b>"+m.N.toFixed(1)+"</b>"+CW.map(w=>"<td>"+(m.E*w).toFixed(2)).join("")+"<td>"+(m.h?n0(m.h[0])+(m.h[1]?"":"*")+"<small>"+m.yr.toFixed(1)+" 年</small>":"—")+"</tr>"+(CO==m.c?"<tr class=x><td colspan=11><div class=xw>近四季 EPS "+m.f.ltm+"、營收 "+n0(m.f.lr)+" 億、淨利 "+m.f.ln.toFixed(1)+" 億;近三年淨利率 "+m.f.own+"%<br>估計淨利 =(近四季淨利 + 近四季營收 × 近三年淨利率)÷ 2 = <b>"+m.N.toFixed(1)+" 億</b>,÷ "+m.f.sh+" 億股 = <b>"+m.E.toFixed(2)+" 元</b>"+(m.X>=.05||m.X<=-.05?"<br>其中<b>業外約 "+m.X.toFixed(2)+" 元</b>、本業約 "+(m.E-m.X).toFixed(2)+" 元"+(m.f.xo?" <b style='color:#c0392b'>⚠ 業外占比高,不一定每年都有,先看本業那個數字</b>":""):"")+"<br>近四季 EPS 拆開:本業 "+m.f.ce+"、業外 "+m.f.xe+"<br>實際單季 EPS:"+m.f.qs.slice(-4).map(q=>q[0].replace("Q"," Q")+" <b>"+q[2]+"</b>(業外 "+q[3]+")").join("、")+"<br>現價 "+m.f.px+"、近四季本益比 "+(m.f.pe||"虧損")+(m.h?"<br>在手工程 "+n0(m.h[0])+" 億("+(m.h[1]?"還沒認列的餘額":"合約總額,包含已認列的部分")+","+m.h[2]+")<a target=_blank rel=noopener href='"+E(m.h[3])+"'>來源</a>":"")+"</div></td></tr>":"")).join("")+"</tbody></table></div>";
$("cn").innerHTML="<b>目前本益比</b> = 現價 ÷ 近四季 EPS;<b>2027 本益比</b> = 現價 ÷ 左邊估計的 2027 EPS。<span style='color:#1b7a3d'>綠色</span>比目前低,<span style='color:#b35c00'>橘色</span>比目前高。<br><b>在手</b>:在手工程億元,下面是大約可以做幾年;* 是合約總額,包含已認列的部分,年數會偏高。<br><b>業外</b>:EPS 裡估計來自投資、處分資產、利息等本業以外的部分,用「稅後淨利 − 營業利益 × 80%」推算,<b>不是公司公布的數字</b>。以前虧損、現在少繳稅的公司(像新建)會被高估。<b style='color:#c0392b'>紅字</b>代表占四分之一以上。<br><b>準確度:</b>用同樣方法回推 2016~2025 年 85 筆,EPS 誤差中位數 35%,只能看大概。季別用營造業過去各季淨利比重 18/24/26/32% 攤。沒有假設營收成長。<br>股價、財報資料到 @@SD@@。估算,不是投資建議。";
/* 現在符合回測條件的公司 */
const y=Math.max(2027,NY),B=SUM(y).filter(m=>FN[m.code]&&m.t).map(m=>{const f=FN[m.code],w=/^權益([\d.]+)/.exec(m.tn),k=(w?+w[1]/m.tt:1)*(m.rs*RZ+m.L.reduce((a,o)=>a+(o.amt||0)*(o.lo==null?RZ:Math.min(RZ,(o.lo+o.hi)/200)),0));return {m,x:k/f.r12,k,r:f.r12}}).sort((a,b)=>b.x-a.x),pk=B.filter(b=>b.x>=1.5),G=L.filter(m=>m.ok).sort((a,b)=>a.f.pe-b.f.pe);
$("bs").innerHTML="<div style='font-size:14.5px'><b>建設公司:</b>在「交屋高峰年」的前一年 10 月到當年 1 月買,抱到 6 月底最好;高峰年結束就不要再追。4 月到 10 月買通常最差。<br><b>營造公司:</b>9 月底前後買,或本益比 13 倍以下而且獲利比去年好的時候買。<br><b>常見錯誤:</b>建設股本益比看起來很低時,常常是獲利最高峰,之後反而跌。</div><div class=s style='margin-top:8px'><b style='color:#1a7f37'>"+y+" 年估計入帳是近 12 個月營收 1.5 倍以上的建設公司:</b> "+(pk.length?"":"目前沒有")+"</div><div class=lk>"+pk.map(b=>"<span>"+sk2(b.m.code,b.m.co)+"<span class=s>估 "+n0(b.k)+" 億 / 近 12 月 "+n0(b.r)+" 億 = <b>"+b.x.toFixed(1)+" 倍</b></span></span>").join("")+"</div><div class=s style='margin-top:8px'><b style='color:#1a7f37'>本益比 13 倍以下、近四季 EPS 高於去年的營造公司:</b> "+(G.length?"":"目前沒有")+"</div><div class=lk>"+G.map(m=>"<span>"+sk2(m.c,m.n)+"<span class=s>本益比 <b>"+m.f.pe+"</b>・近四季 "+m.f.ltm+"(去年 "+m.f.e25+")"+(m.f.xo?" <b style='color:#c0392b'>⚠ 業外約 "+m.f.xe+" 元,只算本業本益比 "+(m.f.cpe||"—")+"</b>":"")+"</span></span>").join("")+"</div><div class=s>⚠ = 近四季 EPS 有四分之一以上估計來自業外(投資、處分資產等),不一定每年都有,本益比會看起來偏低。每天平均成交不到 300 萬元的沒列。<br>估計入帳只算完工案,越延後越不準。這是條件篩選,不是買進建議。</div>"}
$("cb").onclick=e=>{if(e.target.closest("a,.sk"))return;const h=e.target.closest("th[data-k]"),t=e.target.closest(".r");if(h){const k=+h.dataset.k;if(k==CK)CA=-CA;else{CK=k;CA=k==0||k==4?1:-1}CC()}else if(t){CO=CO==t.dataset.c?null:t.dataset.c;CC()}};
const bi=e=>{const g=e.target.closest(".bar");if(!g)return;const L=BL(+g.dataset.s);document.querySelectorAll(".z").forEach(z=>z.style.opacity=g.contains(z)?1:.45);$("i").innerHTML="<b>"+Y+" "+BQ.find(b=>b[0]==g.dataset.s)[1]+"・"+L.length+" 案</b>:"+L.map(o=>(LY(o)[2]?"✅":"")+E(o.n)+"("+E(o.co)+" "+o.code+")").join("、")};$("v").onclick=bi;$("v").onmousemove=bi;SR();CC();
const u=k=>[...new Set(D.map(o=>o[k]))];$("co").innerHTML="<option value=''>全部公司"+u("co").map(c=>"<option>"+c).join("");$("ci").innerHTML="<option value=''>全部縣市"+u("city").map(c=>"<option>"+c).join("");
$("pe").innerHTML=YS.map(y=>"<option value="+y+(y==Y?" selected":"")+">"+y+" 年完工").join("")+"<option value=x>2026 已完工、交屋中<option value=c>全部年度";let K="s",A=1,S=null;function R(){const w=$("q").value.trim().toLowerCase().replace(/台/g,"臺").split(/\s+/).filter(Boolean),p=$("pe").value;let L=D.filter(o=>(p=="c"||(p=="x"?o.s==20260&&!(o.lic&&+o.lic.slice(0,4)>=2027):LY(o)[0]==p))&&(!$("co").value||o.co==$("co").value)&&(!$("ci").value||o.city==$("ci").value)&&w.every(z=>(o.n+o.co+o.code+o.city+o.area+o.road).toLowerCase().replace(/台/g,"臺").includes(z)));
L.sort((a,b)=>{const x=a[K],y=b[K];if(x==null||x==="")return 1;if(y==null||y==="")return -1;return (typeof x=="number"?x-y:x.localeCompare(y,"zh-Hant"))*A});document.querySelectorAll("th[data-k]").forEach(t=>{t.className=(t.className.includes("l")?"l ":"")+(t.dataset.k==K?"on":"")});
$("n").textContent=L.length+" 案・點一列看細節,點表頭排序";$("t").innerHTML=L.map(o=>{const j=D.indexOf(o),c=o.s==20260||o.lic?"g":o.s<20280?"o":"n";return `<tr class="r${S==j?" sel":""}" data-j=${j}><td class=l><b>${E(o.n)}</b><td class=l data-l=公司>${sk2(o.code,o.co)}<td class=l data-l=位置>${E(o.city+o.area)}<td data-l=戶數>${o.hh??"—"}<td data-l=總銷>${o.amt?o.amt+" 億":"—"}<td data-l=銷售率>${rt(o)}<td class=l data-l=完工><span class="b ${c}">${E(o.lic?"✅ "+o.lic.replaceAll("-","/")+" 使照":o.fin)}</span><td class=l data-l=入帳>${E(o.inc||"未寫")}</tr>`+(S==j?`<tr class=x><td colspan=8>${o.lic?"✅ 政府資料:"+o.lic.replaceAll("-","/")+" 核發使用執照(公司原本說法:"+E(o.fin)+")<br>":""}${o.note?"📝 "+E(o.note)+"<br>":""}${o.rec?"🏛 政府備查 "+o.rec.replaceAll("-","/")+"・"+E(o.city+o.area+o.road)+"<br>":"🏛 預售備查檔裡沒找到(可能是成屋銷售,或案名還沒對上)<br>"}${o.geo?`📍 <a target=_blank rel=noopener href="https://www.google.com/maps/search/?api=1&query=${o.geo[0]},${o.geo[1]}">看地圖</a>${o.geo[2]==2?"(用路名定位,位置是大概)":""}・`:""}📄 <a target=_blank rel=noopener href="${E(o.src)}">來源</a>(${o.sd})</td></tr>`:"")}).join("")}
$("t").onclick=e=>{if(e.target.closest("a,.sk"))return;const r=e.target.closest(".r");if(r){S=S==r.dataset.j?null:+r.dataset.j;R()}};document.querySelectorAll("th[data-k]").forEach(t=>t.onclick=()=>{if(K==t.dataset.k)A=-A;else{K=t.dataset.k;A=["hh","amt","lo"].includes(K)?-1:1}R()});["q","co","ci","pe"].forEach(i=>$(i).oninput=R);R();
const X=@@X@@;function Z(id,L,h){const b=$(id);if(!b)return;let k=0,a=-1,pk=null,al=0;const f=()=>{const c=$("lci").value,w=$("lq").value.trim().replace(/台/g,"臺").split(/\s+/).filter(Boolean);let M=L.filter(o=>(!c||o[1]==c)&&w.every(z=>(o[0]+o[1]+o[2]+o[4]).replace(/台/g,"臺").includes(z)));M.sort((p,q)=>{const x=p[h[k][1]],y=q[h[k][1]];if(x==null)return 1;if(y==null)return -1;return(typeof x=="number"?x-y:x.localeCompare(y,"zh-Hant"))*a});const n=al?M.length:20;
b.innerHTML="<div class=s>"+M.length+" 案</div><div style='overflow:auto;max-height:70vh'><table class=y><thead><tr>"+h.map((z,i)=>"<th data-i="+i+" style='cursor:pointer' class='"+(z[2]?"":"l ")+(i==k?"on":"")+"'>"+z[0]).join("")+"</tr></thead><tbody>"+M.slice(0,n).map(o=>"<tr class='r"+(pk==o?" sel":"")+"' data-j="+L.indexOf(o)+">"+h.map(z=>"<td"+(z[2]?"":" class=l")+">"+(z[1]==1?E(o[1]+o[2]):o[z[1]]==null?"—":z[3]?z[3](o[z[1]]):E(String(o[z[1]]).replaceAll("-","/")))).join("")+"</tr>").join("")+"</tbody></table></div>"+(M.length>20?"<button type=button class=mo>"+(al?"收合":"顯示全部 "+M.length+" 案")+"</button>":"")};
b.onclick=e=>{const t=e.target.closest("th"),q=e.target.closest(".r");if(t){const i=+t.dataset.i;if(i==k)a=-a;else{k=i;a=h[i][2]||h[i][1]==5?-1:1}f()}else if(e.target.closest(".mo")){al=!al;f()}else if(q){const o=L[+q.dataset.j];pk=pk==o?null:o;f()}};f();return f}
if(X){const c1=$("lci");c1.innerHTML="<option value=''>四縣市"+X.c.map(c=>"<option>"+c).join("");const F=[Z("lz",X.z,[["取得使照",5],["案名",0],["位置",1],["建商",4],["戶數",3,1],["花多久",6,1,v=>v+" 個月"]]),Z("lw",X.w,[["備查日",5],["案名",0],["位置",1],["建商",4],["戶數",3,1],["已過",6,1,v=>v+" 個月"]])].filter(Boolean);$("lq").oninput=c1.oninput=()=>F.forEach(f=>f())}/* 個股彈窗:K 線、基本資料、新聞 */
const KD=window.STK0||{};let KW=1,KC=null;const KR=[245,260,999],KA=[0,0,1],HD=window.STKH0||{},hf=c=>HD[c]?Promise.resolve(HD[c]):fetch("stkh_"+c+".json").then(r=>r.ok?r.json():null).then(j=>HD[c]=j).catch(()=>null),RG=[[["半年",122],["1 年",245],["3 年",735]],[["2 年",104],["5 年",260],["10 年",520]],[["5 年",60],["10 年",120],["全部",999]]];const kf=c=>KD[c]?Promise.resolve(KD[c]):fetch("stk_"+c+".json").then(r=>r.ok?r.json():null).then(j=>KD[c]=j).catch(()=>null);
const mo=k=>{const o=[];let p=null;k.forEach(a=>{const m=a[0].slice(0,7);if(m!=p){o.push([...a]);p=m}else{const w=o[o.length-1];w[0]=a[0];w[2]=Math.max(w[2],a[2]);w[3]=Math.min(w[3],a[3]);w[4]=a[4];w[5]+=a[5];w[6]=w[6]||a[6]}});return o};
const adj=(k,e)=>{const o=new Array(k.length);let f=1,z=e.length-1;for(let i=k.length-1;i>=0;i--){const a=k[i];while(z>=0&&e[z][0]>a[0]){f*=e[z][1];z--}o[i]=f==1?a:[a[0],a[1]*f,a[2]*f,a[3]*f,a[4]*f,a[5],a[6]]}return o};
const wk=k=>{const o=[];let p=null;k.forEach(a=>{const d=new Date(a[0]+"T00:00Z"),m=new Date(d-((d.getUTCDay()+6)%7)*864e5).toISOString().slice(0,10);if(m!=p){o.push([a[0],...a.slice(1)]);p=m}else{const w=o[o.length-1];w[0]=a[0];w[2]=Math.max(w[2],a[2]);w[3]=Math.min(w[3],a[3]);w[4]=a[4];w[5]+=a[5];w[6]=w[6]||a[6]}});return o};
const ma=(k,n)=>{let s=0;return k.map((a,i)=>{s+=a[4]-(i>=n?k[i-n][4]:0);return i>=n-1?s/n:null})};
function KL(){const j=KD[KC],kr=KA[KW]?adj(j.k,j.e||[]):j.k,k0=KW==2?mo(kr):KW?wk(kr):kr,N=[[20,60,240],[12,48],[12,60]][KW],U=["日","週","月"][KW],f2=v=>KA[KW]?+v.toFixed(2):v,MA=N.map(n=>ma(k0,n)),n=Math.min(k0.length,KR[KW]),s=k0.length-n,k=k0.slice(s),C=["#1a8fd1","#d81b80","#e6a100"],W=Math.max(270,Math.min(880,$("kc").clientWidth||720)),H=W<500?270:330,V=70,R=46,hi=Math.max(...k.map(a=>a[2]),...MA.flatMap(m=>m.slice(s).filter(x=>x))),lo=Math.min(...k.map(a=>a[3]),...MA.flatMap(m=>m.slice(s).filter(x=>x))),X=i=>4+(i+.5)*(W-R-8)/n,Yy=v=>14+(hi-v)/(hi-lo||1)*(H-28),bw=Math.max(.6,(W-R-8)/n*.7),cw=Math.min(1,Math.max(.5,(W-R-8)/n*.4)),ym=a=>+a[0].slice(0,4)*12+ +a[0].slice(5,7)-1,sp=(ym(k[n-1])-ym(k[0])+1)/(W<500?5:7),st=[1,2,3,6,12,24,36,48,60].find(z=>z>=sp)||60,vm=Math.max(...k.map(a=>a[5]),1);let g="";
for(let i=0;i<5;i++){const v=lo+(hi-lo)*i/4;g+="<line x1=0 x2="+(W-R)+" y1="+Yy(v)+" y2="+Yy(v)+" stroke='#eef1f5'/><text x="+(W-R+4)+" y="+(Yy(v)+4)+" font-size=12.5 fill='#7a8592'>"+(v>=60?v.toFixed(0):v.toFixed(1))+"</text>"}
let pm="";k.forEach((a,i)=>{const u=a[4]>=a[1],c=u?"#d9382f":"#1f9d55",y1=Yy(Math.max(a[1],a[4])),y2=Yy(Math.min(a[1],a[4]));g+="<line x1="+X(i)+" x2="+X(i)+" y1="+Yy(a[2])+" y2="+Yy(a[3])+" stroke-width="+cw+" stroke='"+c+"'/><rect x="+(X(i)-bw/2)+" y="+y1+" width="+bw+" height="+Math.max(1,y2-y1)+" fill='"+c+"'/><rect x="+(X(i)-bw/2)+" y="+(H+V-a[5]/vm*V)+" width="+bw+" height="+a[5]/vm*V+" fill='"+c+"' opacity=.6 />"+(a[6]?"<text x="+X(i)+" y="+(H-2)+" text-anchor=middle font-size=11 fill='#5a32a3'>◆</text>":"");const m=a[0].slice(0,7);if(m!=pm&&ym(a)%st==0&&X(i)>18&&X(i)<W-R-14)g+="<text x="+X(i)+" y="+(H+V+15)+" font-size=12 fill='#7a8592' text-anchor=middle>"+(st>=12?m.slice(0,4):m.slice(2).replace("-","/"))+"</text>";pm=m});
MA.forEach((m,z)=>{g+="<polyline fill=none stroke='"+C[z]+"' stroke-width=1.6 points='"+m.slice(s).map((v,i)=>v?X(i).toFixed(1)+","+Yy(v).toFixed(1):"").join(" ")+"'/>"});
$("kc").innerHTML="<svg id=kv viewBox='0 0 "+W+" "+(H+V+22)+"' style='touch-action:pan-y'>"+g+"<line id=kl y1=0 y2="+(H+V)+" stroke='#66717f' stroke-dasharray='3 3' visibility=hidden /></svg>";
const say=i=>{const a=k[i],p=k0[s+i-1];$("kt").innerHTML="<b>"+a[0].replaceAll("-","/")+["",  " 當週"," 當月"][KW]+"</b> 收 <b>"+f2(a[4])+"</b>"+(p&&(KA[KW]||!a[6])?" <span style='color:"+(a[4]>=p[4]?"#d9382f":"#1f9d55")+"'>"+((a[4]/p[4]-1)*100).toFixed(1)+"%</span>":"")+(a[6]?" <b style='color:#5a32a3'>◆ 除權息</b>":"")+"<br>開 "+f2(a[1])+" 高 "+f2(a[2])+" 低 "+f2(a[3])+" 量 "+a[5].toLocaleString()+" 張 "+N.map((q,z)=>MA[z][s+i]?"<span style='color:"+C[z]+"'>"+q+U+" "+MA[z][s+i].toFixed(1)+"</span>":"").join(" ")};say(n-1);
const mv=e=>{const b=$("kv").getBoundingClientRect(),t=e.touches?e.touches[0]:e,i=Math.max(0,Math.min(n-1,Math.floor(((t.clientX-b.left)/b.width*W-4)/((W-R-8)/n))));$("kl").setAttribute("x1",X(i));$("kl").setAttribute("x2",X(i));$("kl").setAttribute("visibility","visible");say(i)};const v=$("kv");v.onmousemove=mv;v.onclick=mv;v.addEventListener("touchstart",mv,{passive:true});v.addEventListener("touchmove",mv,{passive:true});
document.querySelectorAll("#kb1 button").forEach(b=>b.className=+b.dataset.w==KW?"on":"");$("kb2").innerHTML=RG[KW].map(z=>"<button type=button data-r="+z[1]+(z[1]==KR[KW]?" class=on":"")+">"+z[0]+"</button>").join("")+"<button type=button data-a=1"+(KA[KW]?" class=on":"")+">還原權息</button>";$("kn2").innerHTML=(j.h==null?"⏳ 較早的股價讀取中…<br>":j.h?"":"⚠ 目前只有近三年股價,更早的要等下次更新。<br>")+(KA[KW]?"<b>已還原權息</b>:把配息配股加回去,看得出真正賺賠;以前的價格會比當時實際成交價低。":"◆ 是除權息,股價會往下調,不是真的跌。要看真正漲跌請點「還原權息」。")+"(圖上從 "+k[0][0].slice(0,7).replace("-","/")+" 開始)"}
function BR(id,L,f){if(!L.length){$(id).innerHTML="<div class=s>還沒有資料</div>";return}const m=Math.max(...L.map(x=>Math.abs(x[1])),.01),mn=Math.min(0,...L.map(x=>x[1])),W=720,h=110,sp=m*(mn<0?1:0)+m,z=h*(m/sp),b=W/L.length,o=$(id);o.innerHTML="<div class=kt style='min-height:26px'>"+f(L[L.length-1])+"</div><svg viewBox='0 0 "+W+" "+(h+4)+"'>"+L.map((x,i)=>{const H=Math.abs(x[1])/sp*h;return "<rect data-i="+i+" x="+(i*b)+" y=0 width="+b+" height="+(h+4)+" fill=transparent /><rect pointer-events=none x="+(i*b+b*.15)+" y="+(x[1]>=0?z-H:z)+" width="+b*.7+" height="+Math.max(1,H)+" rx=2 fill='"+(x[1]>=0?"#5b8fd0":"#c0392b")+"'/>"}).join("")+"</svg>";const mv=e=>{const t=e.target.closest("[data-i]");if(t)o.firstChild.innerHTML=f(L[+t.dataset.i])};o.lastChild.onmousemove=mv;o.lastChild.onclick=mv}
let PO=1;function PB(j,a){const o=$("kpb"),B=(j.pb||[]),v=B.filter(x=>x[1]!=null).map(x=>x[1]),e=(j.fn||{}).ltm,pe=e>0?a[4]/e:null,bd=j.g=="bd";if(!j.pb){o.innerHTML="<div class=s>估值還沒算,下次更新後會出現。</div>";return}
const bad=pe==null||pe>60?"近四季"+(e>0?"獲利太少(本益比超過 60 倍)":"虧損")+",本益比法不適用,請改看完工時程和股息。":v.length<24?"可用的本益比不到 24 個月,還不能算。":"";if(bad){o.innerHTML="<div class=pbn>⚪ "+bad+"</div>";return}
const m=v.reduce((s,x)=>s+x,0)/v.length,sd=Math.sqrt(v.reduce((s,x)=>s+(x-m)**2,0)/v.length),z=(pe-m)/sd,LV=[["很便宜","#0b6b3a","#d5f0de"],["便宜","#1b7a3d","#e6f6ea"],["合理","#5b6470","#eef1f5"],["偏高","#b35c00","#fff0dc"],["非常高","#b3261e","#fde4e1"]],wl=sd/m>.5,l=z<=-2?0:z<=-1?1:z<1?2:z<2?3:4,b=[-2,-1,0,1,2].map(k=>m+k*sd),fx=x=>x>=100?x.toFixed(0):x>=50?x.toFixed(1):x.toFixed(2);
const W=Math.max(270,Math.min(880,o.clientWidth||720)),H=190,R=62,po=PO&&B[0]&&B[0].length>3,Lm=po?40:4,hi=Math.max(b[4],...v)*1.04,lo=Math.max(0,Math.min(b[0],...v)*.96),X=i=>Lm+(i+.5)*(W-R-4-Lm)/B.length,Y=x=>8+(hi-x)/(hi-lo||1)*(H-16);let g="";
b.forEach((x,k)=>{if(x>0)g+="<line x1="+(po?Lm:0)+" x2="+(W-R)+" y1="+Y(x)+" y2="+Y(x)+" stroke='"+LV[k][1]+"' stroke-dasharray='"+(k==2?"":"4 3")+"' opacity=.75 />"});let ly=-99;[4,3,2,1,0].forEach(k=>{if(b[k]>0){const y=Math.max(Y(b[k])+4,ly+13);ly=y;g+="<text x="+(W-R+3)+" y="+y+" fill='"+LV[k][1]+"'>"+["−2σ","−1σ","平均","+1σ","+2σ"][k]+" "+b[k].toFixed(1)+"</text>"}});
let p="",pen=0;B.forEach((x,i)=>{if(x[1]==null){pen=0;return}p+=(pen?"L":"M")+X(i).toFixed(1)+" "+Y(x[1]).toFixed(1);pen=1});g+="<path d='"+p+"' fill=none stroke='#1a5fb4' stroke-width=2 />";if(po){const q=B.map(x=>x[3]),ph=Math.max(...q),pl=Math.min(...q),PY=x=>8+(ph-x)/(ph-pl||1)*(H-16);g+="<path d='"+q.map((x,i)=>(i?"L":"M")+X(i).toFixed(1)+" "+PY(x).toFixed(1)).join("")+"' fill=none stroke='#8a3fc7' stroke-width=1.8 stroke-dasharray='5 3' stroke-linejoin=round />";[0,.25,.5,.75,1].forEach(k=>{const x=pl+(ph-pl)*k;g+="<text x="+(Lm-5)+" y="+(PY(x)+4)+" text-anchor=end fill='#8a3fc7'>"+(x>=100?x.toFixed(0):x.toFixed(1))+"</text>"})}B.forEach((x,i)=>{if(x[0].slice(5)=="01")g+="<text x="+X(i)+" y="+(H+13)+" text-anchor="+(X(i)<Lm+14?"start":"middle")+" fill='#7a8592'>"+(W<500?x[0].slice(2,4)+"年":x[0].slice(0,4))+"</text>"});
const T=bd?[["便宜以下","286","+0.6%","44%","1.35","−39%","−1.5%","+1.0%"],["合理","2,063","+11.8%","59%","1.84","−25%","+10.8%","+12.2%"],["偏高以上","729","+11.7%","60%","1.78","−24%","+9.2%","+13.2%"],["全部","3,078","+10.7%","58%","1.75","−27%","+9.8%","+11.2%"]]:[["便宜以下","65","+30.8%","89%","2.57","+0%","+19.0%","+34.6%"],["合理","490","+25.9%","71%","3.07","−15%","+10.0%","+31.7%"],["偏高以上","135","+16.4%","73%","2.07","−14%","+8.0%","+20.5%"],["全部","690","+24.5%","73%","2.83","−14%","+10.3%","+30.0%"]];
o.innerHTML="<div class=pbh style='background:"+LV[l][2]+";color:"+LV[l][1]+"'><b>"+LV[l][0]+"</b><span>目前本益比 "+pe.toFixed(1)+" 倍,自己近 5 年平均 "+m.toFixed(1)+" 倍("+(z>=0?"+":"−")+Math.abs(z).toFixed(1)+" 個標準差)"+(wl?"・參考性低":"")+"</span></div>"+(bd&&l<2?"<div class=dvw>⚠ 建設公司的「便宜」不是買點:獲利跟著交屋走,交完屋本益比最低,股價常常還會跌</div>":"")
+(wl?"<div class=pbn>⚪ 這檔的本益比忽高忽低(標準差超過平均的一半),換算成股價沒有參考價值,所以只列倍數</div>":"")+"<div class=pbg>"+b.map((x,k)=>"<div style='background:"+LV[k][2]+";color:"+LV[k][1]+"'"+(k==l?" class=on":"")+"><small>"+["很便宜","便宜","合理(平均)","偏高","非常高"][k]+"</small><b>"+(wl?"—":x>0?fx(x*e)+" 元":"—")+"</b><small>"+(x>0?x.toFixed(1)+" 倍":"算不出來")+"</small></div>").join("")+"</div><div class='yt y2' id=pbo><button type=button"+(PO?" class=on":"")+">疊加股價</button><span class=s style='align-self:center;margin-left:8px'><b style='color:#1a5fb4'>━ 本益比(右)</b>"+(po?" <b style='color:#8a3fc7'>┅ 股價(左,已還原權息)</b>":"")+"</span></div><div class=kt id=pbt style='min-height:26px'></div><svg id=pbs viewBox='0 0 "+W+" "+(H+18)+"' style='touch-action:pan-y'>"+g+"<line id=pbl y1=0 y2="+H+" stroke='#66717f' stroke-dasharray='3 3' visibility=hidden /></svg><details class=lbt><summary>怎麼看、回測表(點開)</summary><div>價格 = 本益比 × 近四季 EPS "+e+" 元。很便宜 = 平均減 2 個標準差、便宜 = 減 1 個、偏高 = 加 1 個、非常高 = 加 2 個。下一季財報出來,EPS 變了,價格也會跟著變。虧損或超過 60 倍的月份不列入("+v.length+" / "+B.length+" 個月可用)。</div><div><b>回測:上市櫃"+(bd?"建設":"營造")+"公司</b>,每月底看、隔天買、抱一年,已扣成本 0.47%</div><div style='overflow-x:auto'><table><tr><th>燈號<th>筆數<th>平均<th>勝率<th>賺賠比<th>最差一成<th>2019 以前<th>2020 起</tr>"+T.map(x=>"<tr>"+x.map(y=>"<td>"+y).join("")).join("")+"</table></div><div>"+(bd?"<b>建設公司不要用這個當買點</b>:便宜的反而最差,請看交屋時程和排名分數。":"<b>營造公司可以參考</b>:低於自己平均 1 個標準差時,勝率比較高、賠得比較少;偏高以上報酬少很多。但便宜只有 65 筆、時間重疊,樣本不多。")+"</div></details>";
const say=i=>{const x=B[i],q=x[1];$("pbt").innerHTML="<b>"+x[0].replace("-","/")+"</b> 本益比 "+(q==null?"—(虧損或超過 60 倍)":"<b>"+q.toFixed(1)+"</b> 倍・"+LV[(q-m)/sd<=-2?0:(q-m)/sd<=-1?1:(q-m)/sd<1?2:(q-m)/sd<2?3:4][0])+(x.length>3?" <span style='color:#8a3fc7'>股價 <b>"+x[2]+"</b> 元"+(Math.abs(x[3]-x[2])>.005?"(還原後 "+x[3]+")":"")+"</span>":"")};say(B.length-1);$("pbo").firstChild.onclick=()=>{PO=1-PO;const op=o.querySelector("details").open;PB(j,a);$("kpb").querySelector("details").open=op};const mv=ev=>{const r=$("pbs").getBoundingClientRect(),t=ev.touches?ev.touches[0]:ev,i=Math.max(0,Math.min(B.length-1,Math.floor(((t.clientX-r.left)/r.width*W-Lm)/((W-R-4-Lm)/B.length))));$("pbl").setAttribute("x1",X(i));$("pbl").setAttribute("x2",X(i));$("pbl").setAttribute("visibility","visible");say(i)},q=$("pbs");q.onmousemove=mv;q.onclick=mv;q.addEventListener("touchstart",mv,{passive:true});q.addEventListener("touchmove",mv,{passive:true})}
function DV(j,a){const o=$("kdv");if(!j.dv){o.innerHTML="<div class=s>股利還沒抓到,下次更新後會出現。</div>";return}
const y1=+a[0].slice(0,4),p2=v=>v==null?"—":v.toFixed(2)+"%",m2=v=>v==null?"—":""+(+v.toFixed(2)),sv=e=>e[2]?(e[3]-e[1])*(1-1/(1+e[2]/10)):0,R=[];
for(let y=y1;y>y1-5;y--){const E_=j.dv.filter(e=>+e[0].slice(0,4)==y),ok=E_.every(e=>e[4]),sm=f=>E_.reduce((s,e)=>s+f(e),0);R.push({y,E:E_,n:y<j.y0,ok,c:ok?sm(e=>e[1]):null,s:ok?sm(e=>e[2]):null,t:ok?sm(e=>e[1]+e[2]):null,cy:ok?sm(e=>e[1]/e[3]*100):null,ty:sm(e=>(ok?e[1]+sv(e):e[1])/e[3]*100)})}
const d0=new Date(new Date(a[0]+"T00:00Z")-365*864e5).toISOString().slice(0,10),L=j.dv.filter(e=>e[0]>d0);let cu=0;L.forEach((e,i)=>{let f=1;L.slice(i).forEach(q=>f*=1+(q[2]||0)/10);cu+=e[4]?e[1]/f:0});const V=R.filter(x=>!x.n&&x.ok&&!(x.y==y1&&!x.E.length&&+a[0].slice(5,7)<10)),av=k=>V.length?V.reduce((s,x)=>s+x[k],0)/V.length:null;let K="y",A=-1,P=null;
/* 股息穩定度:年年配 40、金額平穩 30、沒有大減 15、賺得到才配 15;舊的現金股利先還原後來的配股 */
let ST=null;if(V.length>=3&&V.length==R.filter(x=>!x.n&&!(x.y==y1&&!x.E.length&&+a[0].slice(5,7)<10)).length){let fc=1;const C=V.map(x=>{let u=0;[...x.E].reverse().forEach(e=>{fc*=1+e[2]/10;u+=e[1]/fc});return u}).reverse(),Y=V.map(x=>x.y).reverse(),k=C.length,m=C.reduce((u,v)=>u+v,0)/k,pd=C.filter(v=>v>0).length;
if(!m)ST={n:0,p:[0,0,0,0],pd,k,ct:0,w:0};else{const cv=Math.sqrt(C.reduce((u,v)=>u+(v-m)**2,0)/k)/m,ct=C.filter((v,i)=>i&&v<C[i-1]*.8).length,q=C.map((v,i)=>{const e=j.f[(Y[i]-1)+"Q4"];return v>0&&e?(v<=e[2]?1:0):null}).filter(v=>v!=null),cr=q.length?q.reduce((u,v)=>u+v,0)/q.length:.5,p=[40*pd/k,30*Math.max(0,1-2*cv),15*(1-ct/(k-1)),15*cr*pd/k],lm=(j.fn||{}).ltm;ST={n:Math.round(p.reduce((u,v)=>u+v,0)),p:p.map(Math.round),pd,k,ct,w:lm!=null&&C[k-1]>0&&lm<C[k-1]?[lm,C[k-1]]:0}}}
const so=()=>{if(!ST)return "<div><small>股息穩定度(滿分 100)</small><b>—</b><small>上市櫃不到 3 年,還不能算</small></div>";const z=!ST.pd?["沒配息","#66717f"]:ST.n>=80?["穩定","#1b7a3d"]:ST.n>=60?["普通","#a85b00"]:["不穩定","#c0392b"];return "<div><small>股息穩定度(滿分 100)</small><b style='color:"+z[1]+"'>"+ST.n+" 分 <span style='font-size:13px'>"+z[0]+"</span></b><small>"+ST.k+" 年配了 "+ST.pd+" 年"+(ST.ct?",明顯減息 "+ST.ct+" 次":"")+"</small></div>"},
sw=()=>(ST&&ST.w?"<div class=dvw>⚠ 近四季 EPS "+ST.w[0]+" 元,不夠配最近一年的現金股利 "+(+ST.w[1].toFixed(2))+" 元,明年很可能減息</div>":""),
sd=()=>ST?"<details class=lbt><summary>股息穩定度怎麼算、準不準(點開)</summary><div><b>這檔的分數</b>:年年配息 "+ST.p[0]+" / 40、金額平穩 "+ST.p[1]+" / 30、沒有大減 "+ST.p[2]+" / 15、賺得到才配 "+ST.p[3]+" / 15。以前的股利已還原後來的配股。</div><div><b>驗證</b>(全台配息公司 2014~2025,9,610 筆,看隔年股息有沒有守住 8 成):80 分以上 82% 守住、減半 5%;60~79 分 69%、14%;60 分以下 64%、23%。<b>當年 EPS 不夠配的,只有 29% 守住</b>,所以有 ⚠ 時不要只看分數。</div><div>分數只看配息穩不穩,不代表股價會漲。</div></details>":"";
const f=()=>{const op=o.querySelector("details")?.open;const H=[["y","年度"],["c","現金(元)"],["s","股票(元)"],["t","合計"],["cy","現金殖利率"],["ty","含配股"]];o.innerHTML="<div class=dvt><div><small>目前現金殖利率</small><b>"+(L.every(e=>e[4])?(cu/a[4]*100).toFixed(2)+"%":"—")+"</b><small>近一年配息 ÷ 現在股價</small></div><div><small>近 5 年平均現金殖利率</small><b>"+p2(av("cy"))+"</b><small>沒配息的年度算 0"+(V.length<5?",只有 "+V.length+" 年":"")+"</small></div>"+so()+"</div>"+sw()+sd()+"<div style='overflow-x:auto'><table class=dvb><thead><tr>"+H.map(h=>"<th data-k="+h[0]+">"+h[1]+(K==h[0]?A>0?" ▲":" ▼":"")).join("")+"</tr></thead><tbody>"+[...R].sort((x,y)=>A*((x[K]??-1)-(y[K]??-1))).map(x=>"<tr data-y="+x.y+(P==x.y?" class=sel":"")+"><td>"+x.y+(x.n?"<td colspan=5>還沒上市櫃":!x.E.length?"<td>沒配<td>沒配<td>0<td>0%<td>0%":"<td>"+m2(x.c)+"<td>"+m2(x.s)+"<td>"+m2(x.t)+"<td><b>"+p2(x.cy)+"</b><td>"+p2(x.ty))).join("")+"</tbody></table></div><div class=kt style='min-height:42px'>"+(P==null?"點一列看除權息日期和當時股價,點表頭可以排序。":(R.find(x=>x.y==P).E.map(e=>"<b>"+e[0].replaceAll("-","/")+"</b> 前一天收 "+e[3]+" 元:"+(e[4]?[e[1]?"現金 "+(+e[1].toFixed(2))+" 元":"",e[2]?"股票 "+(+e[2].toFixed(2))+" 元(1 張多配 "+Math.round(e[2]*100)+" 股)":""].filter(Boolean).join("、"):"合計 "+e[1]+" 元(現金和股票還沒分開)")).join("<br>")||P+" 年沒有配股配息"))+"</div><div class=s>年度是除權息那一年,殖利率用除權息前一天的收盤價算。股票股利 1 元 = 每張配 100 股,配股會讓股價往下調,不是多賺,「含配股」只供參考。"+(j.dv.some(e=>!e[4])?"「—」是現金和股票還沒分開。":"")+"</div>";if(op)o.querySelector("details").open=true};
f();o.onclick=e=>{const h=e.target.closest("th"),q=e.target.closest("tr[data-y]");if(h){const k=h.dataset.k;if(K==k)A=-A;else{K=k;A=-1}f()}else if(q){const y=+q.dataset.y;P=P==y?null:y;f()}}}
function OP(c){const m=$("km");KC=c;m.hidden=false;document.body.style.overflow="hidden";$("kz").innerHTML="讀取中…";kf(c).then(j=>{if(KC!=c)return;const nm=j?j.n:c,q=encodeURIComponent(nm+" "+c),lk="<div class=lk style='font-size:13.5px'><a target=_blank rel=noopener href='https://tw.stock.yahoo.com/quote/"+c+"'>Yahoo 股市</a><a target=_blank rel=noopener href='https://goodinfo.tw/tw/StockDetail.asp?STOCK_ID="+c+"'>Goodinfo</a><a target=_blank rel=noopener href='https://news.google.com/search?q="+q+"&hl=zh-TW&gl=TW&ceid=TW:zh-Hant'>更多新聞</a></div>";
if(!j||!j.k.length){$("kz").innerHTML="<h3>"+E(nm)+" "+c+"</h3><p>還沒抓到這檔的資料,下次更新後會有。</p>"+lk;return}
const k=j.k,a=k[k.length-1],p=k[k.length-2],f=j.fn||{},y=k.slice(-245),h=Math.max(...y.map(x=>x[2])),l=Math.min(...y.map(x=>x[3])),M=j.m,l3=M.slice(-3).reduce((s,x)=>s+x[1],0),p3=M.slice(-15,-12).reduce((s,x)=>s+x[1],0),g=(n,v)=>"<div><small>"+n+"</small>"+v+"</div>",cs=D.filter(o=>o.code==c);
$("kz").innerHTML="<h3>"+E(nm)+" "+c+" <span style='font-size:20px'>"+a[4]+"</span> <span style='font-size:14px;color:"+(a[4]>=p[4]?"#d9382f":"#1f9d55")+"'>"+(a[6]?"除權息":(a[4]>=p[4]?"▲":"▼")+Math.abs((a[4]/p[4]-1)*100).toFixed(2)+"%")+"</span></h3><div class=s>"+a[0].replaceAll("-","/")+" 收盤,股價跟著 6/6 網站的資料更新</div><div class=yt id=kb1 style='margin:8px 0 0'><button type=button data-w=0>日線</button><button type=button data-w=1>週線</button><button type=button data-w=2>月線</button></div><div class='yt y2' id=kb2></div><div class=kt id=kt></div><div id=kc></div><div class=s id=kn2 style='min-height:38px'></div><div class=kg>"+g("近四季本益比",f.pe?f.pe+" 倍":"—")+g("近四季 EPS",f.ltm??"—")+g((f.ey||"")+" 年 EPS",f.e25??"—")+g("其中本業 / 業外(估)",f.ce!=null?f.ce+" / <span"+(f.xo?" style='color:#c0392b'":"")+">"+f.xe+"</span>":"—")+g("只算本業的本益比",f.cpe?f.cpe+" 倍":"—")+g("股本",f.sh?(f.sh*10).toFixed(1)+" 億":"—")+g("一年最高 / 最低",h+" / "+l)+g("距一年高點",((a[4]/h-1)*100).toFixed(1)+"%")+g("近 3 月營收年增",p3?((l3/p3-1)*100).toFixed(0)+"%":"—")+g("近三年淨利率",f.own!=null?f.own+"%":"—")+"</div><b>本益比估值(和自己近 5 年比)</b><div id=kpb></div><b>近 5 年股利</b><div id=kdv></div><b>月營收(億元)</b><div id=km1></div><b>單季 EPS(元)</b><div id=km2></div>"+(cs.length?"<b>完工案</b><div class=s style='margin-bottom:8px'>"+cs.slice(0,14).map(o=>E(o.n)+"("+E(o.lic?o.lic+" 使照":o.fin)+(o.amt?"・"+n0(o.amt)+" 億":"")+")").join("、")+"</div>":"")+"<b>📰 近期新聞</b><div class=kn>"+(j.nw&&j.nw.length?j.nw.map(x=>"<a target=_blank rel=noopener href='"+E(x[2])+"'>"+E(x[1])+"<br><small>"+x[0].replaceAll("-","/")+" "+E(x[3])+"</small></a>").join(""):"<div class=s>新聞還沒抓到,下次更新後會出現,可以先點「更多新聞」。</div>")+"</div>"+lk;
KL();$("kb1").onclick=e=>{const b=e.target.closest("button");if(b){KW=+b.dataset.w;KL()}};$("kb2").onclick=e=>{const b=e.target.closest("button");if(!b)return;if(b.dataset.a)KA[KW]=1-KA[KW];else KR[KW]=+b.dataset.r;KL()};
if(j.h==null)hf(c).then(z=>{if(j.h==null){if(z&&z.k&&z.k.length&&String(z.k[z.k.length-1][0])<j.k[0][0].replaceAll("-","")){j.k=z.k.map(a=>{const d=""+a[0];return [d.slice(0,4)+"-"+d.slice(4,6)+"-"+d.slice(6),...a.slice(1)]}).concat(j.k);j.e=(z.e||[]).concat(j.e||[]);j.h=1}else j.h=z?1:0}if(KC==c&&$("kb2"))KL()});PB(j,a);DV(j,a);BR("km1",M.slice(-24),x=>{const o=M.find(z=>z[0]==(+x[0].slice(0,4)-1)+x[0].slice(4));return "<b>"+x[0].replace("-","/")+"</b> "+x[1].toFixed(1)+" 億"+(o&&o[1]?"・年增 "+((x[1]/o[1]-1)*100).toFixed(0)+"%":"")});
const Fq=Object.keys(j.f).sort(),qs=Fq.map(q=>{const n=+q[5],b=n>1?j.f[q.slice(0,5)+(n-1)]:[0,0,0];return b?[q,+((j.f[q][1]-b[1])/(f.sh||1)).toFixed(2)]:null}).filter(Boolean).slice(-12);BR("km2",qs,x=>"<b>"+x[0].replace("Q"," Q")+"</b> "+x[1]+" 元<span class=s>(用現在股數換算)</span>")})}
const CL=()=>{$("km").hidden=true;document.body.style.overflow="";KC=null};document.addEventListener("click",e=>{const b=e.target.closest(".sk");if(b){e.preventDefault();OP(b.dataset.k)}else if(e.target.id=="km"||e.target.closest(".kx"))CL()});document.addEventListener("keydown",e=>{if(e.key=="Escape")CL()});{const k=new URLSearchParams(location.search).get("k");if(k&&/^\w+$/.test(k)){try{history.replaceState(null,"",location.pathname+location.hash)}catch(e){}OP(k)}}</script></body></html>'''
