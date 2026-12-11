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
import json
import os
import re
import shutil
import sys
import time
import urllib.parse
import urllib.request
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
    for (y, rc), rec in recs.items():
        end = end_of(rec["dt"])
        if not end:
            continue
        q = {"y": end[0], "m": end[1], "fqn": RC_FQN[rc], "rcept": rec["rcept"],
             "fs": "연결" if rec["fs"] == "CFS" else "별도"}
        for k in ("rv", "op", "ni", "pt", "ow"):
            v = rec.get(k)
            if rc != "11011":
                q[k] = v[0] if v else None
            else:  # 4분기 = 연간 - 3분기 누적
                q3 = recs.get((y, "11014"), {}).get(k)
                q[k] = (v[0] - q3[1]) if (v and v[0] is not None and q3 and q3[1] is not None) else None
        out[(q["y"], q["m"])] = q
    qs = []
    for key in sorted(out):
        q = out[key]
        y, m = key
        fy = y + 1 if m > fye else y
        row = {"y": y, "m": m, "cal": f"{y % 100:02d}.{(m + 2) // 3}Q", "fqn": q["fqn"],
               "fq": None if fye == 12 else f"{fy}년 {q['fqn']}Q",
               "rcept": q["rcept"], "fs": q["fs"]}
        for k in ("rv", "op", "ni", "pt", "ow"):
            row[k] = eok(q[k])
        qs.append(row)
    idx = {(q["y"], q["m"]): q for q in qs}
    for q in qs:
        p = idx.get((q["y"] - 1, q["m"]))
        q["prev"] = {k: p[k] for k in ("rv", "op", "ni", "ow")} if p else None
        py, pm = add_months(q["y"], q["m"], -3)
        pq = idx.get((py, pm))
        q["pq"] = {"rv": pq["rv"], "op": pq["op"]} if pq else None
    return qs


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
    d = call("list.json", corp_code=corp, bgn_de=(today - timedelta(days=90)).strftime("%Y%m%d"),
             end_de=today.strftime("%Y%m%d"), page_count="100")
    if d.get("status") != "000":
        return []
    out = []
    for r in d.get("list", []):
        nm = re.sub(r"\s+", " ", r.get("report_nm", "")).strip()
        if DISC_RE.search(nm):
            out.append({"nm": nm, "dt": r.get("rcept_dt"), "no": r.get("rcept_no")})
    return out[:3]


def main():
    now = datetime.now(KST)
    today = now.date()
    with open(os.path.join(ROOT, "corps.json"), encoding="utf-8") as f:
        corps = json.load(f)["corps"]
    years = list(range(today.year - 3, today.year + 1))
    per = collect(corps, years)
    result = []
    for c in corps:
        qs = quarters(c, per[c["corp"]])
        if not qs:
            print(f"[경고] {c['name']}: 정기보고서 숫자를 못 받음")
            continue
        disc = disclosures(c["corp"], today)
        last = qs[-1]
        base = (last["rcept"] or "")[:8]
        newer = [x for x in disc if (x["dt"] or "") > base and NEWER_RE.search(x["nm"])]
        result.append({**{k: c[k] for k in ("name", "stock", "corp", "fye", "blog")},
                       "ttm": ttm(qs), "next": next_report(last, c["fye"]),
                       "disc": disc, "newer": newer, "q": qs[-12:]})
    data = {"asof": today.isoformat(), "updated": now.strftime("%Y-%m-%d %H:%M"), "corps": result}
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "data.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    for name in ("index.html",):
        shutil.copy(os.path.join(ROOT, name), os.path.join(OUT, name))
    print(f"종목 {len(result)}/{len(corps)} · 호출 {CALLS}")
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
