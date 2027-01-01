#!/usr/bin/env python3
"""6탄 SOXL 과열·과매도 참고 레이더 — data.json 자동 갱신 (Yahoo Finance chart API, 표준 라이브러리만)

- 원본: Yahoo Finance v8 chart API 일별 종가 (SOXL·SOXX·SPY·^VIX·^VXN·^VIX3M·HYG·LQD·^TNX·DX-Y.NYB)
- 산출 data.json: {cal0, dates, first, last, n, s, notes, as_of, updated}
  - 달력 = SPY 거래일 오프셋(일), 2009-01-02 ~ 마지막 완료 거래일
  - s[심볼][i] = 그 날의 종가(분할조정, 소수 자리수는 지표별 고정), 결측은 직전 값으로 forward-fill
  - SOXL은 상장 전(2010-03-11 미만) 구간 null
- 장중에 실행되면 미완성 당일 봉은 제외한다.
- data.json 내용이 그대로면 파일을 다시 쓰지 않는다(불필요한 커밋 방지).
- 지표 계산은 페이지(코어 JS)가 data.json 원본으로 그대로 수행한다(기존 v2 UI·Wilson CI 로직 유지).
"""
import datetime
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'data.json')

UA = 'Mozilla/5.0'
CAL0 = datetime.date(2009, 1, 1)
NY = ZoneInfo('America/New_York')
SOXL_START = datetime.date(2010, 3, 11)

FILES = {
    'SPY': 'SPY',
    'SOXL': 'SOXL',
    'SOXX': 'SOXX',
    'VIX': '^VIX',
    'VXN': '^VXN',
    'VIX3M': '^VIX3M',
    'HYG': 'HYG',
    'LQD': 'LQD',
    'TNX': '^TNX',
    'DXY': 'DX-Y.NYB',
}
DEC = {'SOXL': 4, 'SOXX': 4, 'SPY': 4, 'VIX': 2, 'VXN': 2, 'VIX3M': 2, 'HYG': 4, 'LQD': 4, 'TNX': 3, 'DXY': 3}
ORDER = ['SOXL', 'SOXX', 'SPY', 'VIX', 'VXN', 'VIX3M', 'HYG', 'LQD', 'TNX', 'DXY']


def fetch_chart(symbol, p1):
    p2 = int(time.time())
    qs = urllib.parse.urlencode({
        'period1': p1, 'period2': p2, 'interval': '1d',
        'events': 'div,split', 'includeAdjustedClose': 'true',
    })
    last_err = None
    for host in ('query1.finance.yahoo.com', 'query2.finance.yahoo.com'):
        for attempt in range(3):
            try:
                url = f'https://{host}/v8/finance/chart/{urllib.parse.quote(symbol)}?{qs}'
                req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'application/json'})
                with urllib.request.urlopen(req, timeout=60) as resp:
                    data = json.load(resp)
                res = data['chart']['result'][0]
                if not res.get('timestamp'):
                    raise RuntimeError('empty timestamp')
                return res
            except Exception as e:  # noqa: BLE001
                last_err = e
                time.sleep(2.0 * (attempt + 1))
    raise RuntimeError(f'Yahoo chart fetch failed for {symbol}: {last_err}')


def completed_closes(res):
    """{NY date: close} — 완료된 일봉만. 미완성 당일 봉은 제외."""
    meta = res['meta']
    ts = res['timestamp']
    q = res['indicators']['quote'][0]
    tz = ZoneInfo(meta['exchangeTimezoneName'])
    reg = (meta.get('currentTradingPeriod') or {}).get('regular') or {}
    now = time.time()
    rows = []
    for i, t in enumerate(ts):
        c = q['close'][i]
        if c is None:
            continue
        rows.append((t, datetime.datetime.fromtimestamp(t, tz).date(), float(c)))
    if rows and reg.get('end') and now < reg['end'] and rows[-1][0] >= reg.get('start', 0):
        # DX-Y.NYB(달러 인덱스)처럼 currentTradingPeriod.regular가 종일 창(00:00~24:00)으로
        # 오는 심볼은 실제 정산(18:00 ET) 뒤에도 reg.end(자정) 전이라 당일 봉이 미완성으로
        # 잘못 잘린다. 종일 창이면 봉 날짜 18:05(거래소 현지) 이후엔 완료된 봉으로 본다.
        end = reg['end']
        if reg['end'] - reg.get('start', 0) >= 20 * 3600:
            d = rows[-1][1]
            end = min(end, datetime.datetime(d.year, d.month, d.day, 18, 5, tzinfo=tz).timestamp())
        if now < end:
            rows = rows[:-1]
    out = {}
    for _, d, c in rows:
        out[d] = c
    return out


def main():
    p1 = int(datetime.datetime(2008, 12, 1, tzinfo=datetime.timezone.utc).timestamp())
    closes = {}
    for k, sym in FILES.items():
        closes[k] = completed_closes(fetch_chart(sym, p1))
        time.sleep(0.5)

    spy_dates = sorted(d for d in closes['SPY'] if d > CAL0)
    if not spy_dates:
        raise RuntimeError('empty SPY calendar')
    last_date = spy_dates[-1]
    # 모든 심볼의 마지막 완료 거래일이 같아야 한다(휴장일·결측 예외 없음)
    for k in ORDER:
        ds = [d for d in closes[k] if CAL0 < d <= last_date]
        if not ds or ds[-1] != last_date:
            raise RuntimeError(f'{k}: last completed date differs ({ds[-1] if ds else None} vs {last_date})')

    dates = [(d - CAL0).days for d in spy_dates]
    n = len(spy_dates)
    s = {}
    notes = []
    for k in ORDER:
        m = closes[k]
        arr = []
        last = None
        ff = 0
        miss_raw = 0
        for d in spy_dates:
            if k == 'SOXL' and d < SOXL_START:
                arr.append(None)
                continue
            v = m.get(d)
            if v is None:
                miss_raw += 1
                if last is None:
                    arr.append(None)
                else:
                    arr.append(round(last, DEC[k]))
                    ff += 1
            else:
                last = v
                arr.append(round(v, DEC[k]))
        s[k] = arr
        if miss_raw:
            notes.append({'symbol': k, 'missing_on_calendar': miss_raw, 'forward_filled': ff})

    out = {
        'cal0': str(CAL0),
        'dates': dates,
        'first': str(spy_dates[0]),
        'last': str(last_date),
        'n': n,
        's': s,
        'notes': notes,
        'as_of': str(last_date),
        'updated': str(last_date),
    }

    # --- 검증 ---
    for k in ORDER:
        assert len(s[k]) == n, k
        nonnull = [v for v in s[k] if v is not None]
        assert nonnull and all(v > 0 for v in nonnull), k
        assert s[k][-1] is not None and s[k][-1] == round(closes[k][last_date], DEC[k]), k
    assert sum(1 for v in s['SOXL'] if v is not None) > 4000
    today = datetime.datetime.now(datetime.timezone.utc).date()
    if (today - last_date).days > 10:
        raise RuntimeError(f'stale data: as_of {last_date} is {(today - last_date).days} days old')

    text = json.dumps(out, ensure_ascii=False, separators=(',', ':')) + '\n'
    old = open(OUT, encoding='utf-8').read() if os.path.exists(OUT) else None
    if old != text:
        with open(OUT, 'w', encoding='utf-8') as f:
            f.write(text)
        print('wrote', OUT, len(text), 'bytes')
    else:
        print('data.json unchanged')

    print(f'as_of {out["last"]} · n {n} ({spy_dates[0]}~{last_date}) · SOXL {sum(1 for v in s["SOXL"] if v is not None)}거래일')
    for k in ORDER:
        print(f'  {k:6s} last {s[k][-1]}')
    print('notes', notes)


if __name__ == '__main__':
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print('ERROR:', e, file=sys.stderr)
        sys.exit(1)
