"""베어곰 실적 현황판 빌드 스크립트.

OpenDART 에서 추적 종목의 분기 실적을 받아 _site/data.json 을 만들고
index.html 을 _site/ 로 복사한다. 표준 라이브러리만 쓴다.

환경변수
  OPENDART_KEY  OpenDART 인증키 (GitHub Actions secret). 출력하지 않는다.
  DART_CACHE    (선택) 응답 캐시 폴더. 오프라인 시험용.
  DART_OFFLINE  (선택) "1" 이면 네트워크를 쓰지 않고, 캐시에 없는 요청은
                DART_CACHE/missing.txt 에 적고 빈 응답으로 처리한다.
"""
import hashlib
import html
import io
import json
import os
import re
import shutil
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "_site")
KST = timezone(timedelta(hours=9))
API = "https://opendart.fss.or.kr/api/"
RC_ORDER = ["11013", "11012", "11014", "11011"]  # 1분기, 반기, 3분기, 사업
RC_FQN = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}

KEY = os.environ.get("OPENDART_KEY", "").strip()
CACHE = os.environ.get("DART_CACHE", "").strip()
OFFLINE = os.environ.get("DART_OFFLINE") == "1"
CALLS = {"net": 0, "cache": 0, "miss": 0}


def call(endpoint, **params):
    """OpenDART 호출. 인증키는 URL 로그·캐시 이름에 남기지 않는다."""
    pub = urllib.parse.urlencode(sorted(params.items()))
    cpath = None
    if CACHE:
        h = hashlib.sha1(f"{endpoint}?{pub}".encode()).hexdigest()[:16]
        cpath = os.path.join(CACHE, f"{endpoint.split('.')[0]}_{h}.json")
        if os.path.exists(cpath):
            CALLS["cache"] += 1
            with open(cpath, encoding="utf-8") as f:
                return json.load(f)
    if OFFLINE:
        CALLS["miss"] += 1
        with open(os.path.join(CACHE, "missing.txt"), "a", encoding="utf-8") as f:
            f.write(f"{endpoint}?{pub}\t{os.path.basename(cpath)}\n")
        return {"status": "999", "message": "offline miss"}
    if not KEY:
        sys.exit("OPENDART_KEY 가 없습니다.")
    url = f"{API}{endpoint}?{urllib.parse.urlencode({'crtfc_key': KEY, **params})}"
    last = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                data = json.loads(r.read().decode("utf-8"))
            break
        except Exception as e:  # 네트워크 일시 오류는 재시도
            last = e
            time.sleep(2 * (attempt + 1))
    else:
        raise RuntimeError(f"{endpoint} 호출 실패: {type(last).__name__}")
    CALLS["net"] += 1
    if data.get("status") == "020":
        sys.exit("OpenDART 일일 호출 한도 초과")
    if cpath and data.get("status") in ("000", "013"):
        os.makedirs(CACHE, exist_ok=True)
        with open(cpath, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    time.sleep(0.12)
    return data


def doc_text(no):
    """공시 원문(document.xml, zip). 표 칸을 ' | ' 로 이은 글자로 돌려준다. 실패하면 빈 문자열."""
    cpath = os.path.join(CACHE, f"doc_{no}.zip") if CACHE else None
    raw = None
    if cpath and os.path.exists(cpath):
        CALLS["cache"] += 1
        with open(cpath, "rb") as f:
            raw = f.read()
    elif OFFLINE:
        CALLS["miss"] += 1
        with open(os.path.join(CACHE, "missing.txt"), "a", encoding="utf-8") as f:
            f.write(f"document.xml?rcept_no={no}\tdoc_{no}.zip\n")
        return ""
    else:
        if not KEY:
            return ""
        url = f"{API}document.xml?{urllib.parse.urlencode({'crtfc_key': KEY, 'rcept_no': no})}"
        for attempt in range(3):
            try:
                with urllib.request.urlopen(url, timeout=30) as r:
                    raw = r.read()
                break
            except Exception:
                time.sleep(2 * (attempt + 1))
        CALLS["net"] += 1
        time.sleep(0.12)
        if raw and raw[:2] == b"PK" and cpath:
            os.makedirs(CACHE, exist_ok=True)
            with open(cpath, "wb") as f:
                f.write(raw)
    if not raw or raw[:2] != b"PK":
        return ""
    out = []
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for n in z.namelist():
            b = z.read(n)
            for enc in ("utf-8", "cp949"):
                try:
                    t = b.decode(enc)
                    break
                except UnicodeDecodeError:
                    t = ""
            t = re.sub(r"(?i)<style[\s\S]*?</style>", " ", t)
            t = html.unescape(re.sub(r"<[^>]+>", " | ", t))
            out.append(re.sub(r"(\s*\|\s*)+", " | ", t))
    return " ".join(out)


def num(s):
    if s is None:
        return None
    s = str(s).replace(",", "").strip()
    if s in ("", "-"):
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def eok(v):
    return None if v is None else round(v / 1e8, 1)


def end_of(dt):
    """'2025.10.01 ~ 2026.06.30' -> (2026, 6)"""
    m = re.findall(r"(\d{4})\.(\d{2})\.(\d{2})", dt or "")
    if not m:
        return None
    y, mo, _ = m[-1]
    return int(y), int(mo)


def add_months(y, m, k):
    t = y * 12 + (m - 1) + k
    return t // 12, t % 12 + 1


def month_end(y, m):
    ny, nm = add_months(y, m, 1)
    return date(ny, nm, 1) - timedelta(days=1)


MULTI_MAP = {
    "매출액": "rv",
    "영업수익": "rv",
    "영업이익": "op",
    "영업이익(손실)": "op",
    "법인세차감전 순이익": "pt",
    "당기순이익(손실)": "ni",
    "당기순이익": "ni",
}
OWNER_IDS = {"ifrs-full_ProfitLossAttributableToOwnersOfParent"}
REV_IDS = {"ifrs-full_Revenue"}
REV_NAMES = {"영업수익", "매출액", "수익(매출액)", "매출"}


def owner_row(rows):
    for r in rows:
        if r.get("sj_div") not in ("IS", "CIS"):
            continue
        if r.get("account_id") in OWNER_IDS:
            return r
    for r in rows:
        nm = (r.get("account_nm") or "").replace(" ", "")
        if r.get("sj_div") in ("IS", "CIS") and "지배기업" in nm and "소유주" in nm \
                and "비지배" not in nm and "포괄" not in nm and "주당" not in nm:
            return r
    return None


OP_IDS = {"dart_OperatingIncomeLoss"}
OP_NAMES = {"영업이익", "영업이익(손실)", "영업손실", "영업손익"}


def op_row(rows):
    for r in rows:
        if r.get("sj_div") in ("IS", "CIS") and r.get("account_id") in OP_IDS:
            return r
    for r in rows:
        if r.get("sj_div") in ("IS", "CIS") and (r.get("account_nm") or "").replace(" ", "") in OP_NAMES:
            return r
    return None


def rev_row(rows):
    for r in rows:
        if r.get("sj_div") in ("IS", "CIS") and r.get("account_id") in REV_IDS:
            return r
    for r in rows:
        if r.get("sj_div") in ("IS", "CIS") and (r.get("account_nm") or "").strip() in REV_NAMES:
            return r
    return None


# 영업활동현금흐름. 현금흐름표는 보고서마다 사업연도 첫날부터의 누적값만 공시한다.
CF_IDS = {"ifrs-full_CashFlowsFromUsedInOperatingActivities"}
CF_NAMES = {"영업활동현금흐름", "영업활동으로인한현금흐름", "영업활동순현금흐름"}
PREV_RC = {"11012": "11013", "11014": "11012", "11011": "11014"}


def cf_row(rows):
    cf = [r for r in rows if r.get("sj_div") == "CF"]
    return next((r for r in cf if r.get("account_id") in CF_IDS), None) \
        or next((r for r in cf if re.sub(r"^[IVXⅠ-Ⅹ]+\.\s*", "", (r.get("account_nm") or "").strip()).replace(" ", "") in CF_NAMES), None)


# 재무상태표 3계정(분기 말 잔액). 같은 계정 ID끼리만 비교하도록 ID와 공시 계정명을 함께 싣는다(Q34 규칙 1·2·5).
BS_IDS = {
    "ar": ["ifrs-full_TradeAndOtherCurrentReceivables", "ifrs-full_CurrentTradeReceivables",
           "dart_ShortTermTradeReceivable", "ifrs-full_TradeReceivables"],
    "inv": ["ifrs-full_Inventories", "ifrs-full_InventoriesTotal"],
    "cash": ["ifrs-full_CashAndCashEquivalents"],
}


DEBT_NAMES = {"단기차입금", "장기차입금", "유동성장기차입금", "유동성장기부채", "사채", "유동성사채", "단기사채",
              "전환사채", "유동성전환사채", "교환사채", "신주인수권부사채"}


def bs_items(rows):
    bs = [r for r in rows if r.get("sj_div") == "BS"]
    out = {}
    seen, debt = set(), None  # 차입금·사채 합계(리스부채 제외). 이름이 정확히 같은 줄만 더한다
    for r in bs:
        nm = re.sub(r"\s+", "", r.get("account_nm") or "")
        v = num(r.get("thstrm_amount"))
        if nm in DEBT_NAMES and v is not None and nm not in seen:
            seen.add(nm)
            debt = (debt or 0) + v
    if debt is not None:
        out["debt"] = (debt, "sum", "차입금·사채 합계")
    for k, ids in BS_IDS.items():
        for i in ids:  # 앞에 있는 ID 가 먼저. 비유동·장기 계정은 쓰지 않고, 채권은 이름에 매출채권·수취채권이 있는 것만
            r = next((r for r in bs if r.get("account_id") == i and not re.search(r"(비유동|장기)", r.get("account_nm") or "")
                      and (k != "ar" or re.search(r"(매출채권|수취채권)", r.get("account_nm") or ""))), None)
            if r and num(r.get("thstrm_amount")) is not None:
                out[k] = (num(r.get("thstrm_amount")), i.split("_", 1)[1], re.sub(r"\s+", " ", (r.get("account_nm") or "").strip()))
                break
    return out


# ---------- 손익 흐름도(flows.json) ----------
# 회사 화면의 손익 흐름 그림과 영업외손익 내역 표에 쓰는 항목. 값은 (당기 금액, 누적 금액).
FLOW_IDS = {
    "cogs": {"ifrs-full_CostOfSales"},
    "gp": {"ifrs-full_GrossProfit"},
    "sga": {"dart_TotalSellingGeneralAdministrativeExpenses"},
    "opx": {"dart_OperatingExpenses"},
    "pt": {"ifrs-full_ProfitLossBeforeTax"},
    "ni": {"ifrs-full_ProfitLoss"},
}
FLOW_NAMES = {
    "cogs": {"매출원가"},
    "gp": {"매출총이익", "매출총이익(손실)", "매출총손익"},
    "sga": {"판매비와관리비"},
    "rnd": {"경상연구개발비"},
    "opx": {"영업비용"},
}
# 영업이익과 세전이익 사이 계정(공시 계정명 그대로). 포괄손익(환산·위험회피 등)은 넣지 않는다.
NONOP_NAMES = {"기타수익", "기타이익", "기타비용", "기타손실", "금융수익", "금융비용", "금융원가",
               "투자수익", "투자비용", "지분법손익", "지분법이익", "지분법이익(손실)",
               "지분법투자주식평가이익(손실)", "관계기업투자손익"}


def _nm(r):
    """'II. 영업비용' -> '영업비용', 공백 제거"""
    return re.sub(r"^[IVX]+\.\s*", "", (r.get("account_nm") or "").strip()).replace(" ", "")


def flow_items(rows):
    pl = [r for r in rows if r.get("sj_div") in ("IS", "CIS")]
    val = lambda r: (num(r.get("thstrm_amount")), num(r.get("thstrm_add_amount")))
    out = {}
    for k in ("cogs", "gp", "sga", "rnd", "opx", "pt", "ni"):
        hit = next((r for r in pl if r.get("account_id") in FLOW_IDS.get(k, ())), None) \
            or next((r for r in pl if _nm(r) in FLOW_NAMES.get(k, ())), None)
        if hit:
            out[k] = val(hit)
    for k, fn in (("rev", rev_row), ("op", op_row), ("ow", owner_row)):
        r = fn(rows)
        if r:
            out[k] = val(r)
    nx, seen = [], set()
    for r in pl:
        nm = _nm(r)
        if nm in NONOP_NAMES and nm not in seen:
            seen.add(nm)
            cost = re.search(r"(비용|손실|원가)$", nm) and not nm.endswith("(손실)")
            nx.append((nm, -1 if cost else 1) + val(r))
    out["nx"] = nx
    return out


def flow_for(recs, last):
    """최근 분기 3개월 값(억원). 사업보고서 분기는 연간 - 3분기 누적."""
    key = next((k for k, rec in recs.items() if end_of(rec.get("dt")) == (last["y"], last["m"])), None)
    if not key or "fl" not in recs[key]:
        return None
    y, rc = key
    cur = recs[key]["fl"]
    q3 = recs.get((y, "11014"), {}).get("fl") if rc == "11011" else None
    if rc == "11011" and not q3:
        return None

    def q(pair, prev):
        if not pair or pair[0] is None:
            return None
        if rc != "11011":
            return pair[0]
        return None if (not prev or prev[1] is None) else pair[0] - prev[1]

    f = {k: eok(q(cur.get(k), q3.get(k) if q3 else None))
         for k in ("rev", "cogs", "gp", "sga", "rnd", "opx", "op", "pt", "ni", "ow")}
    # 영업외손익 내역: 항목 합이 (세전이익 - 영업이익)과 0.3억원 안에서 맞을 때만 싣는다
    f["nx"] = None
    if f["op"] is not None and f["pt"] is not None:
        prev = {n: (a, b) for n, s, a, b in (q3 or {}).get("nx", [])}
        items = []
        for nm, sign, a, b in cur.get("nx", []):
            v = q((a, b), prev.get(nm))
            if v and round(v / 1e8, 1) != 0:  # 0.05억원 미만은 표에서 뺀다(합계 대조는 허용 오차 안)
                items.append({"nm": nm, "v": round(sign * v / 1e8, 1)})
        if items and abs(sum(x["v"] for x in items) - (f["pt"] - f["op"])) <= 0.3:
            f["nx"] = sorted(items, key=lambda x: -abs(x["v"]))
    return f


def collect(corps, years):
    """corp -> {(bsns_year, rc): {fs, dt, rcept, key -> (amt, add)}}"""
    codes = ",".join(c["corp"] for c in corps)
    per = {c["corp"]: {} for c in corps}
    for y in years:
        for rc in RC_ORDER:
            d = call("fnlttMultiAcnt.json", corp_code=codes, bsns_year=str(y), reprt_code=rc)
            if d.get("status") != "000":
                continue
            rows = d.get("list", [])
            for corp in per:
                mine = [r for r in rows if r.get("corp_code") == corp]
                if not mine:
                    continue
                fs = "CFS" if any(r.get("fs_div") == "CFS" for r in mine) else "OFS"
                rec = {"fs": fs, "dt": None, "rcept": None}
                for r in mine:
                    if r.get("fs_div") != fs:
                        continue
                    k = MULTI_MAP.get((r.get("account_nm") or "").strip())
                    rec["dt"] = rec["dt"] or r.get("thstrm_dt")
                    rec["rcept"] = rec["rcept"] or r.get("rcept_no")
                    if k and k not in rec:
                        rec[k] = (num(r.get("thstrm_amount")), num(r.get("thstrm_add_amount")))
                per[corp][(y, rc)] = rec
    # 지배주주 순이익, 매출 대체 계정은 단일회사 전체 재무제표에서
    for corp, recs in per.items():
        for (y, rc), rec in recs.items():
            d = call("fnlttSinglAcntAll.json", corp_code=corp, bsns_year=str(y),
                     reprt_code=rc, fs_div=rec["fs"])
            if d.get("status") != "000":
                continue
            rows = d.get("list", [])
            rec["fl"] = flow_items(rows)
            rec["bs"] = bs_items(rows)
            cr = cf_row(rows)
            if cr:
                rec["cf"] = num(cr.get("thstrm_amount"))
            o = owner_row(rows)
            if o:
                rec["ow"] = (num(o.get("thstrm_amount")), num(o.get("thstrm_add_amount")))
            if "rv" not in rec:
                r = rev_row(rows)
                if r:
                    rec["rv"] = (num(r.get("thstrm_amount")), num(r.get("thstrm_add_amount")))
            if "op" not in rec:
                r = op_row(rows)
                if r:
                    rec["op"] = (num(r.get("thstrm_amount")), num(r.get("thstrm_add_amount")))
    return per


def quarters(c, recs):
    fye = c["fye"]
    out = {}
    by_end = {end_of(r["dt"]): (rc, r) for (y, rc), r in recs.items() if end_of(r["dt"])}
    for (y, rc), rec in recs.items():
        end = end_of(rec["dt"])
        if not end:
            continue
        q = {"y": end[0], "m": end[1], "fqn": RC_FQN[rc], "rcept": rec["rcept"],
             "fs": "연결" if rec["fs"] == "CFS" else "별도", "bs": rec.get("bs", {})}
        for k in ("rv", "op", "ni", "pt", "ow"):
            v = rec.get(k)
            if rc != "11011":
                q[k] = v[0] if v else None
            else:  # 4분기 = 연간 - 3분기 누적
                q3 = recs.get((y, "11014"), {}).get(k)
                q[k] = (v[0] - q3[1]) if (v and v[0] is not None and q3 and q3[1] is not None) else None
        # 영업활동현금흐름 3개월 값 = 이번 보고서 누적 - 서른 달 전에 끝난 직전 보고서 누적.
        # 직전 보고서는 기간 끝달로 찾는다(9월 결산 회사는 1분기 보고서의 bsns_year 가 한 해 앞이다).
        cum = rec.get("cf")
        if cum is None or rc == "11013":
            q["cf"] = cum
        else:
            prc, p = by_end.get(add_months(end[0], end[1], -3), (None, None))
            ok = prc == PREV_RC[rc] and p.get("cf") is not None and p.get("fs") == rec["fs"]
            q["cf"] = cum - p["cf"] if ok else None
        out[(q["y"], q["m"])] = q
    qs = []
    for key in sorted(out):
        q = out[key]
        y, m = key
        fy = y + 1 if m > fye else y
        row = {"y": y, "m": m, "cal": f"{y % 100:02d}.{(m + 2) // 3}Q", "fqn": q["fqn"],
               "fq": None if fye == 12 else f"{fy}년 {q['fqn']}Q",
               "rcept": q["rcept"], "fs": q["fs"]}
        for k in ("rv", "op", "ni", "pt", "ow", "cf"):
            row[k] = eok(q[k])
        for k, (v, i, nm) in q.get("bs", {}).items():
            row[k] = eok(v)
            if k not in ("cash", "debt"):
                row[k + "I"], row[k + "N"] = i, nm
        qs.append(row)
    idx = {(q["y"], q["m"]): q for q in qs}
    for q in qs:
        p = idx.get((q["y"] - 1, q["m"]))
        q["prev"] = {k: p[k] for k in ("rv", "op", "ni", "ow")} if p else None
        py, pm = add_months(q["y"], q["m"], -3)
        pq = idx.get((py, pm))
        q["pq"] = {"rv": pq["rv"], "op": pq["op"]} if pq else None
    return qs


def ofs_quarters(c, recs):
    """별도 재무제표 매출·영업이익 3개월 값(corps.json ofs: true 인 종목만). 4분기 = 연간 - 3분기 누적."""
    raw = {}
    for (y, rc), rec in recs.items():
        if not rec.get("dt"):
            continue
        d = call("fnlttSinglAcntAll.json", corp_code=c["corp"], bsns_year=str(y), reprt_code=rc, fs_div="OFS")
        if d.get("status") != "000":
            continue
        rows = d.get("list", [])
        rv, op = rev_row(rows), op_row(rows)
        raw[(y, rc)] = {k: (num(r.get("thstrm_amount")), num(r.get("thstrm_add_amount"))) if r else None
                        for k, r in (("rv", rv), ("op", op))}
    out = []
    for (y, rc), v in raw.items():
        end = end_of(recs[(y, rc)]["dt"])
        row = {"y": end[0], "m": end[1], "cal": f"{end[0] % 100:02d}.{(end[1] + 2) // 3}Q"}
        for k in ("rv", "op"):
            a = v.get(k)
            if rc != "11011":
                row[k] = eok(a[0]) if a else None
            else:
                q3 = (raw.get((y, "11014")) or {}).get(k)
                row[k] = eok(a[0] - q3[1]) if (a and a[0] is not None and q3 and q3[1] is not None) else None
        out.append(row)
    out.sort(key=lambda r: (r["y"], r["m"]))
    return out[-8:]


PRE_KEYS = (("rv", "매출액"), ("op", "영업이익"), ("ni", "당기순이익"), ("ow", "지배기업 소유주지분 순이익"))
UNIT = {"원": 1, "천원": 1e3, "백만원": 1e6, "억원": 1e8}


def parse_prelim(t):
    """잠정실적(공정공시)·손익구조 변동 공시 원문에서 숫자를 뽑는다. 원 단위."""
    def n(s):
        s = (s or "").replace(",", "").strip()
        try:
            return float(s)
        except ValueError:
            return None
    head = t[:3000]
    if "잠정" in head and "당해실적" in t:
        p = re.search(r"당기실적 \| (\d{4})-(\d{2})-\d{2} \| ~ \| (\d{4})-(\d{2})-\d{2}", t)
        u = re.search(r"단위\s*:\s*(백만원|천원|억원|원)", t)
        if not p or not u:
            return None
        out = {"kind": "q", "y": int(p.group(3)), "m": int(p.group(4)),
               "fs": "CFS" if "연결" in head else "OFS"}
        for k, lab in PRE_KEYS:
            mm = re.search(r"\| " + lab + r" \| 당해실적 \| (-?[\d,.]+)", t)
            out[k] = n(mm.group(1)) * UNIT[u.group(1)] if mm and n(mm.group(1)) is not None else None
        return out if out["rv"] is not None or out["op"] is not None else None
    if "손익구조" in head:
        f = re.search(r"재무제표의 종류 \| (연결|개별|별도)", t)
        e = re.search(r"종료일 \| (\d{4})-(\d{2})-\d{2}", t)
        u = re.search(r"변동내용\s*\(단위\s*:\s*(백만원|천원|억원|원)\)", t)
        if not f or not e:
            return None
        mul = UNIT[u.group(1)] if u else 1
        out = {"kind": "y", "y": int(e.group(1)), "m": int(e.group(2)), "fs": "CFS" if f.group(1) == "연결" else "OFS"}
        for k, lab in PRE_KEYS[:3]:
            mm = re.search(r"\| - " + lab + r" \| (-?[\d,.]+)", t)
            out[k] = n(mm.group(1)) * mul if mm and n(mm.group(1)) is not None else None
        out["ow"] = None
        return out if out["rv"] is not None or out["op"] is not None else None
    return None


def prelim(recs, last, newer):
    """정기보고서 뒤 실적 공시로 다음 분기 3개월 값을 만든다. 연간 공시는 3분기 누적을 빼서 4분기로."""
    nxt = add_months(last["y"], last["m"], 3)
    fs = "CFS" if last["fs"] == "연결" else "OFS"
    by_end = {end_of(r["dt"]): (rc, r) for (y, rc), r in recs.items() if end_of(r["dt"])}
    for x in sorted(newer, key=lambda x: x["dt"] or "", reverse=True):
        p = parse_prelim(doc_text(x["no"]))
        if not p or (p["y"], p["m"]) != nxt or p["fs"] != fs:
            continue
        row = {"y": p["y"], "m": p["m"], "cal": f"{p['y'] % 100:02d}.{(p['m'] + 2) // 3}Q",
               "dt": x["dt"], "no": x["no"], "nm": x["nm"]}
        if p["kind"] == "q":
            row["how"] = "잠정실적"
            for k, _ in PRE_KEYS:
                row[k] = eok(p[k])
        else:
            rc3, r3 = by_end.get(add_months(p["y"], p["m"], -3), (None, None))
            if rc3 != "11014":
                continue
            row["how"] = "연간 실적 공시 - 3분기 누적"
            for k in ("rv", "op", "ni"):
                a, c3 = p[k], (r3.get(k) or (None, None))[1]
                row[k] = eok(a - c3) if a is not None and c3 is not None else None
            row["ow"] = None
        if row.get("rv") is not None or row.get("op") is not None:
            return row
    return None


def ttm(qs):
    if len(qs) < 4:
        return None
    last = qs[-4:]
    for a, b in zip(last, last[1:]):
        if add_months(a["y"], a["m"], 3) != (b["y"], b["m"]):
            return None
    out = {}
    for k in ("rv", "op", "ow"):
        vals = [(q["ow"] if q["ow"] is not None else q["ni"]) if k == "ow" else q[k] for q in last]
        out[k] = None if any(v is None for v in vals) else round(sum(vals), 1)
    return out


def next_report(last, fye):
    y, m = add_months(last["y"], last["m"], 3)
    if m == fye:
        kind, days = "사업보고서", 90
    elif (m - fye) % 12 == 6:
        kind, days = "반기보고서", 45
    else:
        kind, days = "분기보고서", 45
    due = month_end(y, m) + timedelta(days=days)
    return {"q": f"{y % 100:02d}.{(m + 2) // 3}Q", "kind": kind, "due": due.strftime("%y.%m.%d")}


DISC_RE = re.compile(r"(분기보고서|반기보고서|사업보고서|잠정|손익구조|결산실적)")
NEWER_RE = re.compile(r"(잠정|손익구조)")


def disclosures(corp, today):
    d = call("list.json", corp_code=corp, bgn_de=(today - timedelta(days=150)).strftime("%Y%m%d"),
             end_de=today.strftime("%Y%m%d"), page_count="100")
    if d.get("status") != "000":
        return []
    out = []
    for r in d.get("list", []):
        nm = re.sub(r"\s+", " ", r.get("report_nm", "")).strip()
        if DISC_RE.search(nm):
            out.append({"nm": nm, "dt": r.get("rcept_dt"), "no": r.get("rcept_no")})
    return out


def watch_events(corp, items, since, today):
    """글 이후(since 포함) 공시 중 항목별 정규식에 맞는 것."""
    if not any(i.get("k") == "event" for i in items):
        return
    d = call("list.json", corp_code=corp, bgn_de=since.replace("-", ""), end_de=today.strftime("%Y%m%d"), page_count="100")
    rows = d.get("list", []) if d.get("status") == "000" else []
    for i in items:
        if i.get("k") != "event":
            continue
        rx = re.compile(i.pop("re"))
        i["ev"] = [{"nm": re.sub(r"\s+", " ", r.get("report_nm", "")).strip(), "dt": r.get("rcept_dt"), "no": r.get("rcept_no")}
                   for r in rows if rx.search(r.get("report_nm", ""))][:3]


def main():
    now = datetime.now(KST)
    today = now.date()
    with open(os.path.join(ROOT, "corps.json"), encoding="utf-8") as f:
        corps = json.load(f)["corps"]
    notes = {}
    if os.path.exists(os.path.join(ROOT, "notes.json")):
        with open(os.path.join(ROOT, "notes.json"), encoding="utf-8") as f:
            notes = json.load(f).get("posts", {})
    years = list(range(today.year - 3, today.year + 1))
    per = collect(corps, years)
    result, flows = [], {}
    for c in corps:
        qs = quarters(c, per[c["corp"]])
        if not qs:
            print(f"[경고] {c['name']}: 정기보고서 숫자를 못 받음")
            continue
        disc = disclosures(c["corp"], today)
        last = qs[-1]
        base = (last["rcept"] or "")[:8]
        newer = [x for x in disc if (x["dt"] or "") > base and NEWER_RE.search(x["nm"])]
        pre = prelim(per[c["corp"]], last, newer) if newer else None
        extra = {"pre": pre} if pre else {}
        if c.get("ofs"):
            extra["ofs"] = ofs_quarters(c, per[c["corp"]])
        ws = notes.get(c["stock"])
        if ws:
            w = json.loads(json.dumps(ws[0]))
            watch_events(c["corp"], w["items"], w["date"], today)
            extra["watch"] = w
        fl = flow_for(per[c["corp"]], last)
        if fl:
            flows[c["stock"]] = fl
        result.append({**{k: c[k] for k in ("name", "stock", "corp", "fye", "blog")}, "skip": c.get("skip", []),
                       "ttm": ttm(qs), "next": next_report(last, c["fye"]),
                       "disc": disc[:3], "newer": newer, "q": qs[-12:], **extra})
    data = {"asof": today.isoformat(), "updated": now.strftime("%Y-%m-%d %H:%M"), "corps": result}
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "data.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(OUT, "flows.json"), "w", encoding="utf-8") as f:
        json.dump({"asof": today.isoformat(), "flows": flows}, f, ensure_ascii=False, separators=(",", ":"))
    for name in ("index.html",):
        shutil.copy(os.path.join(ROOT, name), os.path.join(OUT, name))
    nx_ok = sum(1 for v in flows.values() if v.get("nx"))
    print(f"종목 {len(result)}/{len(corps)} · 흐름도 {len(flows)} · 영업외 내역 {nx_ok} · 호출 {CALLS}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(f"### 실적 현황판 빌드 {data['updated']} KST\n\n")
            f.write("| 종목 | 최근 분기 | 매출 | 영업이익 | 순이익(지배) | 새 공시 |\n|---|---|---:|---:|---:|---|\n")
            for c in result:
                L = c["q"][-1]
                ow = L["ow"] if L["ow"] is not None else L["ni"]
                f.write(f"| {c['name']} | {L['cal']} | {L['rv']} | {L['op']} | {ow} | {len(c['newer'])} |\n")
    if len(result) < len(corps):
        sys.exit(1)


if __name__ == "__main__":
    main()
