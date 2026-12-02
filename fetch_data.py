#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fetch_data.py — 증시 레이더 실데이터 수집 → data.json

무료 소스만 사용 (API 키 불필요):
  - FinanceDataReader : 코스피(KS11)/코스닥(KQ11) 지수 OHLCV
  - yfinance          : 해외 야간 지수선물(ES=F/NQ=F), SOX, VIX, 미10년물, USD/KRW
  - pykrx (선택)       : 투자자별 수급(외국인/기관/개인). KRX_ID/KRX_PW 환경변수가 있을 때만.

대시보드(index.html)가 이 data.json을 불러와 더미 위에 덮어씁니다.
실행:  python fetch_data.py
"""

import json, math, os, sys, datetime

# ============================================================
# 점수 산식 (순수 함수, 0~100, 50=중립 / risk만 높을수록 위험)
# ============================================================
def _clamp(x, lo=0.0, hi=100.0): return max(lo, min(hi, x))

def _lin(x, x_lo, x_hi, y_lo=0.0, y_hi=100.0):
    """x∈[x_lo,x_hi] → [y_lo,y_hi] 선형 매핑(클램프). x_lo>x_hi면 역방향(반전)."""
    if x_hi == x_lo: return (y_lo + y_hi) / 2.0
    t = (x - x_lo) / (x_hi - x_lo)
    t = max(0.0, min(1.0, t))
    return y_lo + t * (y_hi - y_lo)

def _logistic(z): return 1.0 / (1.0 + math.exp(-z))
def _score(x): return int(round(_clamp(x)))

def supply_demand_score(foreign_krw, inst_krw, typical=1.0e12):
    total = (foreign_krw or 0) + (inst_krw or 0)
    return _score(50.0 + 50.0 * math.tanh(total / max(typical, 1.0)))

def macro_score(usdkrw_pct, us10y_bps, sp_pct, nasdaq_pct):
    krw_vote = _lin(usdkrw_pct, 1.0, -1.0)                 # 원화 약세(+)=낮음
    us_eq = 0.5 * sp_pct + 0.5 * nasdaq_pct
    eq_vote = _lin(us_eq, -2.0, 2.0)
    y10_vote = _lin(us10y_bps, 15.0, -15.0, 30.0, 70.0)   # 금리 급등=드래그
    return _score(0.45 * eq_vote + 0.35 * krw_vote + 0.20 * y10_vote)

def rsi(closes, period=14):
    n = len(closes)
    if n < period + 1: return None
    g = l = 0.0
    for i in range(1, period + 1):
        d = closes[i] - closes[i-1]; g += max(d, 0); l += max(-d, 0)
    ag, al = g/period, l/period
    for i in range(period+1, n):
        d = closes[i] - closes[i-1]
        ag = (ag*(period-1) + max(d, 0)) / period
        al = (al*(period-1) + max(-d, 0)) / period
    if al == 0: return 100.0
    return 100.0 - 100.0/(1.0 + ag/al)

def _sma(closes, w): return sum(closes[-w:])/w if len(closes) >= w else None

def technical_score(closes):
    if not closes: return 50
    p = closes[-1]; ma5, ma20, ma60 = _sma(closes,5), _sma(closes,20), _sma(closes,60)
    conds = []
    for ma in (ma5, ma20, ma60):
        if ma is not None: conds.append(p > ma)
    if ma5 and ma20: conds.append(ma5 > ma20)
    if ma20 and ma60: conds.append(ma20 > ma60)
    if ma5 and ma60: conds.append(ma5 > ma60)
    ma_s = 100.0*sum(1 for c in conds if c)/len(conds) if conds else 50.0
    r = rsi(closes, 14); r_s = r if r is not None else 50.0
    return _score(0.60*ma_s + 0.40*r_s)

def sentiment_score(vix, recent_ret_pct):
    vix_vote = _lin(vix, 35.0, 12.0)                  # VIX 낮으면 높음(반전)
    ret_vote = _lin(recent_ret_pct, -5.0, 5.0)
    return _score(0.60*vix_vote + 0.40*ret_vote)

def event_score(flags):
    s = 70.0
    if flags.get('fomc'): s -= 15
    if flags.get('quad'): s -= 12
    elif flags.get('expiry'): s -= 8
    if flags.get('earnings'): s -= 6
    if flags.get('holiday'): s -= 5
    return _score(s)

def classify_event_week(d):
    first = d.replace(day=1)
    offset = (3 - first.weekday()) % 7           # 목요일=3
    second_thu = first + datetime.timedelta(days=offset + 7)
    same = (d.isocalendar()[1] == second_thu.isocalendar()[1] and d.year == second_thu.year)
    quad = same and d.month in (3, 6, 9, 12)
    FOMC_2026 = set()  # 필요 시 연간 FOMC 날짜 입력: {datetime.date(2026,1,28), ...}
    fomc = any(abs((d - f).days) <= 2 for f in FOMC_2026)
    return {'fomc': fomc, 'expiry': same and not quad, 'quad': quad, 'earnings': False, 'holiday': False}

def statistics_score(index_ret_pct):
    return _score(_lin(index_ret_pct, -3.0, 3.0))

WEIGHTS = {'supply':0.25, 'macro':0.20, 'tech':0.20, 'senti':0.15, 'stat':0.12, 'event':0.08}
def condition_score(f):
    num = den = 0.0
    for k, w in WEIGHTS.items():
        if f.get(k) is not None: num += w*f[k]; den += w
    return _score(num/den) if den else 50

def up_probability(cond, k=0.06): return _score(100.0*_logistic(k*(cond-50.0)))

def risk_index(vix, krw_vol=None, vix_chg=None):
    parts = [(_lin(vix, 12.0, 40.0), 0.55)]
    if krw_vol is not None: parts.append((_lin(krw_vol, 0.2, 1.0), 0.30))
    if vix_chg is not None: parts.append((_lin(vix_chg, -50.0, 50.0), 0.15))
    num = sum(v*w for v,w in parts); den = sum(w for _,w in parts)
    return _score(num/den if den else parts[0][0])

def overnight_bias(sp, nq, sox, krw):
    return 0.25*(sp or 0) + 0.30*(nq or 0) + 0.45*(sox or 0) - 0.30*(krw or 0)

# ---- 라벨 ----
def cond_label(c): return '강세' if c>=70 else '상승' if c>=55 else '중립' if c>=45 else '약세 주의' if c>=30 else '약세'
def overall_label(c): return '양호' if c>=70 else '중립' if c>=50 else '주의' if c>=30 else '위험'
def risk_label(r): return '방어적' if r>=55 else '중립' if r>=45 else '공격적'
def night_label(b): return '강한 상승 신호' if b>=1 else '상승 신호' if b>=0.3 else '보합' if b>-0.3 else '하락 신호' if b>-1 else '강한 하락 신호'

FACTOR_DESC = {
    'supply': '외국인/기관 매매 동향, 공매도, 프로그램 매매 등 자금 흐름',
    'macro':  '환율(USD/KRW)·미 국채금리·S&P/나스닥 야간 흐름 등 글로벌 매크로',
    'tech':   '이동평균선(5·20·60)·RSI(14) 등 기술적 지표',
    'senti':  'VIX(공포지수)와 최근 수익률 기반 투자심리',
    'event':  '옵션만기·선물옵션 동시만기·FOMC·실적시즌 등 이벤트 리스크',
    'stat':   '시장폭·지수 수익률 분포 등 통계적 지표',
}

# ============================================================
# 데이터 수집
# ============================================================
def _kst_now():
    """한국 시각(PC·GitHub Actions 시간대와 무관)."""
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).replace(tzinfo=None)

# 지수별 예비 소스 표기 (FDR 기본 KS11/KQ11 은 당일 봉이 늦게 붙는 일이 있다 — 2026-12-02 확인)
_IDX_ALT = {
    'KS11': {'naver': 'NAVER:KOSPI',  'yahoo': '^KS11', 'krx': '1001'},
    'KQ11': {'naver': 'NAVER:KOSDAQ', 'yahoo': '^KQ11', 'krx': '2001'},
}

def _series_fdr(symbol, start):
    import FinanceDataReader as fdr
    s = fdr.DataReader(symbol, start)['Close'].dropna()
    return {i.strftime('%Y-%m-%d'): float(v) for i, v in s.items()}

def _series_yahoo(symbol, start):
    import yfinance as yf
    s = yf.Ticker(symbol).history(start=start, interval='1d', auto_adjust=False)['Close'].dropna()
    return {i.strftime('%Y-%m-%d'): float(v) for i, v in s.items()}

def _series_krx(code, start):
    if not (os.environ.get('KRX_ID') and os.environ.get('KRX_PW')):
        return {}
    from pykrx import stock
    df = stock.get_index_ohlcv(start.replace('-', ''), _kst_now().strftime('%Y%m%d'), code)
    s = df['종가'].dropna()
    return {i.strftime('%Y-%m-%d'): float(v) for i, v in s.items() if float(v) > 0}

def fetch_index(ticker):
    """지수 종가 시계열. 기본은 FinanceDataReader(KS11/KQ11).
    한국 평일 09:00 이후인데 마지막 날짜가 오늘보다 뒤처지면 NAVER(FDR)·yfinance·pykrx 순으로 더 받아
    마지막 날짜가 가장 최신인 소스를 채택하고, FDR 시계열 뒤에 그 소스의 더 최신 봉만 덧붙인다
    (차트·이동평균은 FDR 시계열 그대로 → 기존 계산 유지). 진짜 휴장일엔 모든 소스가 전 거래일을 준다.
    closes(list), price, pct, ret5, date, src 반환."""
    start = (datetime.date.today() - datetime.timedelta(days=160)).strftime('%Y-%m-%d')
    now = _kst_now(); today = now.strftime('%Y-%m-%d')
    base, base_src = {}, None
    try:
        base, base_src = _series_fdr(ticker, start), f'FDR {ticker}'
    except Exception as e:
        print(f'  [지수] FDR {ticker} 실패:', repr(e)[:120], file=sys.stderr)
    last = max(base) if base else ''
    best, best_src = base, base_src
    tried = []
    if (not base) or (last < today and now.weekday() < 5 and now.hour >= 9):
        alt = _IDX_ALT.get(ticker, {})
        for kind, fn in (('naver', _series_fdr), ('yahoo', _series_yahoo), ('krx', _series_krx)):
            sym = alt.get(kind)
            if not sym: continue
            label = {'naver': f'FDR {sym}', 'yahoo': f'yfinance {sym}', 'krx': f'pykrx {sym}'}[kind]
            try:
                s = fn(sym, start)
            except Exception as e:
                print(f'  [지수] {label} 실패:', repr(e)[:120], file=sys.stderr); continue
            if not s: continue
            tried.append(f'{label}={max(s)}')
            if max(s) > (max(best) if best else ''):
                best, best_src = s, label
            if max(best) >= today: break
    if not best:
        raise RuntimeError(f'{ticker} 지수: 모든 소스 실패')
    if best is base:
        merged, src = base, base_src
    elif base:
        merged = dict(base)
        merged.update({d: v for d, v in best.items() if d > last})     # FDR 뒤에 최신 봉만 덧붙임
        src = f'{base_src} + {best_src}({", ".join(d for d in sorted(best) if d > last)})'
    else:
        merged, src = best, best_src
    if tried:
        src += f' [확인: {base_src}={last or "실패"}, ' + ', '.join(tried) + ']'
    dates = sorted(merged)
    closes = [merged[d] for d in dates]
    price = closes[-1]
    pct = (closes[-1]/closes[-2]-1)*100 if len(closes) >= 2 else 0.0
    ret5 = (closes[-1]/closes[-6]-1)*100 if len(closes) >= 6 else 0.0
    return {'closes': closes, 'price': round(price, 2), 'pct': round(pct, 2), 'ret5': round(ret5, 2),
            'date': dates[-1], 'src': src}

def fetch_global():
    """yfinance 일괄 수집 → {key:{value,pct}}."""
    import yfinance as yf
    tk = {'sp':'^GSPC', 'nq':'^IXIC', 'sox':'^SOX', 'vix':'^VIX', 'us10y':'^TNX', 'krw':'KRW=X',
          'sp_fut':'ES=F', 'nq_fut':'NQ=F'}
    out = {}
    df = yf.download(' '.join(tk.values()), period='10d', interval='1d',
                     auto_adjust=True, progress=False, group_by='column')
    close = df['Close']
    for k, t in tk.items():
        try:
            s = close[t].dropna()
            last = float(s.iloc[-1]); prev = float(s.iloc[-2])
            out[k] = {'value': round(last, 2), 'pct': round((last/prev-1)*100, 2), 'date': s.index[-1].strftime('%Y-%m-%d')}
        except Exception as e:
            out[k] = {'value': None, 'pct': None}
    return out

def fetch_market_map(market, top=45):
    """FDR 종목 리스팅 → 시총 상위 종목 [{name,code,cap,pct}] (마켓맵 트리맵용). 로그인 불필요.
    → (rows, 'YYYY-MM-DD' 또는 None). 못 받거나 빈 목록이면 (None, None)(→ 이전 파일 값 이어받기)."""
    try:
        import FinanceDataReader as fdr
        df = fdr.StockListing(market)
        df = df.dropna(subset=['Marcap', 'ChagesRatio'])
        df = df[df['Marcap'] > 0].sort_values('Marcap', ascending=False).head(top)
        rows = [{'name': str(r['Name']), 'code': str(r['Code']),
                 'cap': int(r['Marcap']), 'pct': round(float(r['ChagesRatio']), 2)}
                for _, r in df.iterrows()]
        if rows:
            return rows, None                      # 날짜는 호출 쪽에서 지수 날짜로
        print('  [마켓맵] FDR 빈 목록', file=sys.stderr)
    except Exception as e:
        print('  [마켓맵] FDR 실패:', repr(e)[:120], file=sys.stderr)
    # 예비 경로: KRX 로그인(pykrx)이 되면 같은 값을 KRX 에서 직접 받는다.
    if not (os.environ.get('KRX_ID') and os.environ.get('KRX_PW')):
        return None, None
    try:
        from pykrx import stock
        d = stock.get_nearest_business_day_in_a_week()
        df = stock.get_market_ohlcv(d, market=market)
        # 아직 거래가 없는 날(장 시작 전 등)은 KRX 가 시가총액 0 으로만 채워 준다 → 걸러지면 빈 목록
        df = df[df['시가총액'] > 0].sort_values('시가총액', ascending=False).head(top)
        rows = [{'name': str(stock.get_market_ticker_name(code)), 'code': str(code),
                 'cap': int(r['시가총액']), 'pct': round(float(r['등락률']), 2)}
                for code, r in df.iterrows()]
        if not rows:
            print(f'  [마켓맵] pykrx {d} 빈 목록(거래 전으로 추정)', file=sys.stderr)
        return (rows, f'{d[:4]}-{d[4:6]}-{d[6:8]}') if rows else (None, None)
    except Exception as e:
        print('  [마켓맵] pykrx 실패:', repr(e)[:120], file=sys.stderr)
        return None, None

def fetch_supply(market):
    """pykrx 투자자별 순매수(억원) → (flows, 'YYYY-MM-DD'). KRX_ID/KRX_PW 환경변수 있을 때만.
    못 받거나, 거래 전이라 전부 0/빈 값이면 (None, None) → 이전 파일 값 이어받기."""
    if not (os.environ.get('KRX_ID') and os.environ.get('KRX_PW')):
        return None, None
    try:
        from pykrx import stock
        d = stock.get_nearest_business_day_in_a_week()
        df = stock.get_market_trading_value_by_investor(d, d, market)
        if df is None or df.empty:
            print(f'  [수급] pykrx {d} 빈 표(거래 전으로 추정)', file=sys.stderr)
            return None, None
        # 2026-12-02 확인: 아직 거래가 없는 날짜를 물으면 13행이 오지만 순매수가 전부 0 이다
        if all(float(v or 0) == 0 for v in df['순매수'].tolist()):
            print(f'  [수급] pykrx {d} 순매수 전부 0(거래 전으로 추정)', file=sys.stderr)
            return None, None
        flows = {
            '외국인': round(float(df.loc['외국인', '순매수'])/1e8),
            '기관':   round(float(df.loc['기관합계', '순매수'])/1e8),
            '개인':   round(float(df.loc['개인', '순매수'])/1e8),
        }
        return flows, f'{d[:4]}-{d[4:6]}-{d[6:8]}'
    except Exception as e:
        print('  [수급] pykrx 실패:', repr(e)[:120], file=sys.stderr)
        return None, None

# ============================================================
# 시장별 빌드
# ============================================================
def build_market(name, idx_ticker, g, typical_flow, prev=None):
    """prev = 출력 파일에 이미 있던 같은 시장 값. 수급·마켓맵을 못 받으면 거기서 이어받는다
    (KRX 계정이 없는 GitHub Actions 가 PC 에서 올린 값을 지우지 않게)."""
    idx = fetch_index(idx_ticker)
    prev = prev if isinstance(prev, dict) else {}
    flows, flows_date = fetch_supply(name)
    flows_src = 'new' if flows is not None else None
    if flows is None and isinstance(prev.get('flows'), dict) and prev.get('flowsDate'):
        flows, flows_date, flows_src = prev['flows'], prev['flowsDate'], 'inherited'
    # 수급 점수는 지수와 같은 날의 수급일 때만 실제로 계산(아니면 중립 50, 표시만 이어받음)
    supply_real = flows is not None and flows_date == idx['date']
    mp, map_date = fetch_market_map(name)
    if mp and not map_date: map_date = idx['date']       # FDR 리스팅은 지수 날짜 기준으로 본다
    map_src = 'new' if mp else None
    if not mp and prev.get('map'):
        mp, map_date, map_src = prev['map'], prev.get('mapDate') or prev.get('date'), 'inherited'

    sp, nq, sox = g['sp']['pct'], g['nq']['pct'], g['sox']['pct']
    krw, krw_p = g['krw']['value'], g['krw']['pct']
    vix = g['vix']['value'] or 18.0
    # ^TNX value=수익률(%), pct=수익률의 %변화 → 절대 bp 변화 = value(pp) × pct/100 × 100 = value × pct
    us10y_bps = round((g['us10y']['value'] or 0) * (g['us10y']['pct'] or 0), 1)

    f = {
        'supply': supply_demand_score(((flows.get('외국인') or 0)*1e8 if flows else 0),
                                      ((flows.get('기관') or 0)*1e8 if flows else 0), typical_flow) if supply_real else 50,
        'macro':  macro_score(krw_p or 0, us10y_bps, sp or 0, nq or 0),
        'tech':   technical_score(idx['closes']),
        'senti':  sentiment_score(vix, idx['ret5']),
        'event':  event_score(classify_event_week(datetime.date.today())),
        'stat':   statistics_score(idx['pct']),
    }
    cond = condition_score(f)
    up = up_probability(cond)
    risk = risk_index(vix, vix_chg=g['vix']['pct'])

    bias = overnight_bias(g['sp_fut']['pct'], g['nq_fut']['pct'], sox, krw_p)
    cond_m = _clamp(round(cond + bias*1.5))
    up_m = up_probability(cond_m)

    # 외부 값(yfinance·pykrx)은 None 일 수 있다 → _fs 로 포맷하고 모르는 항목은 문장에서 뺀다
    night = _join_known([('야간 S&P선물', _fs(g['sp_fut']['pct'], '+', '%')), ('SOX', _fs(sox, '+', '%'))])
    krw_s = _fs(krw, ',.1f')
    if krw_s != '-':
        krw_s += f"({_fs(krw_p, '+', '%')})" if krw_p is not None else ''
    night = ', '.join(x for x in (night, f'USD/KRW {krw_s}' if krw_s != '-' else '') if x)
    summary = (f"{name} {_fs(idx['price'], ',')} ({_fs(idx['pct'], '+', '%')}). 종합 컨디션 {cond}점({cond_label(cond)}). "
               + (f"{night}. " if night else '') +
               f"기술적 {f['tech']}·매크로 {f['macro']}·투심 {f['senti']} 수준. (실데이터 자동 요약)")
    fl_s = _join_known([('외국인', _fs((flows or {}).get('외국인'), '+,', '억')),
                        ('기관', _fs((flows or {}).get('기관'), '+,', '억'))]) if flows else ''
    if supply_real and fl_s:
        summary += f" {fl_s}."
    elif flows is not None and fl_s:
        summary += f" (수급은 {_md(flows_date)} 기준: {fl_s}, 점수엔 미반영)"

    if supply_real:
        supply_note = ''
    elif flows is not None:
        supply_note = f' — 수급은 {_md(flows_date)} 기준이라 지수 날짜와 달라 표시만 (현재 중립 추정)'
    else:
        supply_note = ' — KRX 로그인 시 실데이터 (현재 중립 추정)'
    factors = {k: {'score': f[k], 'desc': FACTOR_DESC[k] + (supply_note if k == 'supply' else '')} for k in f}

    return {
        'date': idx['date'], 'price': idx['price'], 'change': round(idx['price']*idx['pct']/100, 2), 'pct': idx['pct'],
        'flows': flows,    # None이면 대시보드가 '데이터 없음' 표시
        'flowsDate': flows_date if flows is not None else None,   # 수급 기준일(지수 날짜와 다르면 이어받은 값)
        'condition': cond, 'conditionLabel': cond_label(cond),
        'up': up, 'down': 100-up,
        'risk': risk, 'riskLabel': risk_label(risk),
        'overall': cond, 'overallLabel': overall_label(cond),
        'summary': summary,
        'delta': f"실데이터 기준 · 현재 리스크 {risk}({risk_label(risk)}). 야간 종합 신호 {_fs(bias, '+.1f', 'p')}({night_label(bias)}). (전일 대비 비교는 누적 데이터 축적 시 제공)",
        'indexSrc': idx.get('src'),                               # 지수 출처(FDR 기본, 뒤처지면 예비 소스로 보충)
        'factors': factors,
        'sectorUp': None, 'sectorDown': None, 'netbuy': None,   # KRX 필요 → 대시보드 더미 유지
        'map': mp,                                              # 마켓맵: 시총 상위 종목(실데이터)
        'mapDate': map_date,                                    # 마켓맵 기준일
        'morning': {
            'condition': cond_m, 'conditionLabel': cond_label(cond_m),
            'up': up_m, 'down': 100-up_m, 'risk': risk, 'riskLabel': risk_label(risk),
            'overall': cond_m, 'overallLabel': overall_label(cond_m),
            'summary': ("[장 시작 전 예측] " +
                        (lambda s: f"{s}. " if s else '')(_join_known([
                            ('야간 S&P선물', _fs(g['sp_fut']['pct'], '+', '%')),
                            ('나스닥선물', _fs(g['nq_fut']['pct'], '+', '%')),
                            ('SOX', _fs(sox, '+', '%')), ('USD/KRW', _fs(krw_p, '+', '%'))], ', ')) +
                        f"종합 야간 신호 {_fs(bias, '+.1f', 'p')} → "
                        f"{'갭 상승' if bias>0.3 else '갭 하락' if bias<-0.3 else '보합권'} 출발 예상. (실데이터 추정)"),
            'delta': f"[아침 기준] 야간 종합 바이어스 {_fs(bias, '+.1f', 'p')}({night_label(bias)}).",
            'factorAdj': {'macro': int(_clamp(bias*2, -8, 8)), 'senti': int(_clamp(bias, -5, 5))},
        },
        '_supplyReal': supply_real, '_flowsSrc': flows_src, '_mapSrc': map_src,
    }

def _fs(v, spec='', suffix='', none='-'):
    """None·NaN·문자열 등 외부 값도 예외 없이 포맷. 못 쓰면 none('-')."""
    try:
        if v is None or (isinstance(v, float) and math.isnan(v)): return none
        return format(v, spec) + suffix
    except Exception:
        return none

def _join_known(parts, sep='·'):
    """(라벨, 값문자열) 중 값이 '-' 가 아닌 것만 이어 붙인다."""
    return sep.join(f'{lab} {val}' for lab, val in parts if val != '-')

def _md(iso):
    """'2026-12-01' → '12월 1일'."""
    try: y, m, d = iso.split('-'); return f'{int(m)}월 {int(d)}일'
    except Exception: return str(iso)

def build_night(g):
    bias = overnight_bias(g['sp_fut']['pct'], g['nq_fut']['pct'], g['sox']['pct'], g['krw']['pct'])
    items = [
        {'key':'sp_fut', 'name':'S&P500 선물',          'ticker':'ES=F',  **g['sp_fut']},
        {'key':'nq_fut', 'name':'나스닥100 선물',        'ticker':'NQ=F',  **g['nq_fut']},
        {'key':'sox',    'name':'필라델피아 반도체(SOX)', 'ticker':'^SOX',  **g['sox']},
        {'key':'krw',    'name':'USD/KRW 환율',          'ticker':'KRW=X', **g['krw']},
        {'key':'vix',    'name':'VIX 변동성',            'ticker':'^VIX',  **g['vix']},
        {'key':'us10y',  'name':'미 국채 10년 (%)',       'ticker':'^TNX',  **g['us10y']},
    ]
    return {
        'isProxy': True, 'bias': round(bias, 2), 'biasLabel': night_label(bias),
        'items': items, 'kospi200Night': None,
        'note': '코스피200 야간선물 실시간 무료 피드가 없어, 해외 지수선물·반도체(SOX)·환율 기반 추정치입니다. '
                'SOX는 삼성전자·SK하이닉스 비중이 큰 코스피의 다음날 개장을 가장 잘 예측하는 지표입니다.',
    }

def main():
    try: sys.stdout.reconfigure(encoding='utf-8')   # Windows cp949 콘솔에서 이모지/한글 깨짐 방지
    except Exception: pass
    print('▶ 실데이터 수집 중...')
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data.json')
    if '--out' in sys.argv:                      # 텔레그램 브리핑 등: 다른 위치에 저장(대시보드 data.json 은 그대로)
        out = os.path.abspath(sys.argv[sys.argv.index('--out') + 1])
        os.makedirs(os.path.dirname(out), exist_ok=True)
    prev = {}                                    # 이전 값(수급·마켓맵 이어받기용)
    try:
        with open(out, encoding='utf-8') as fp: prev = json.load(fp) or {}
    except Exception:
        prev = {}
    g = fetch_global()
    print('  해외/환율:', {k: v['value'] for k, v in g.items()})
    data = {
        'meta': {
            'asOf': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
            'source': 'FinanceDataReader(KS11/KQ11, 뒤처지면 NAVER·yfinance·pykrx 로 당일 봉 보충) + yfinance(ES=F/NQ=F/^SOX/^VIX/^TNX/KRW=X)',
            'isReal': True,
        },
        'KOSPI':  build_market('KOSPI',  'KS11', g, typical_flow=1.0e12, prev=prev.get('KOSPI')),
        'KOSDAQ': build_market('KOSDAQ', 'KQ11', g, typical_flow=3.0e11, prev=prev.get('KOSDAQ')),
        'nightFutures': build_night(g),
    }
    # supplyReal = 수급 점수가 지수와 같은 날 실데이터로 계산됐는지(이어받은 다른 날 값은 아님)
    data['meta']['supplyReal'] = bool(data['KOSPI'].get('_supplyReal'))
    srcs = {mk: (data[mk].pop('_flowsSrc', None), data[mk].pop('_mapSrc', None)) for mk in ('KOSPI', 'KOSDAQ')}
    for mk in ('KOSPI', 'KOSDAQ'): data[mk].pop('_supplyReal', None)   # 내부 플래그 제거
    with open(out, 'w', encoding='utf-8') as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2)
    print(f'✅ 저장: {out}')
    print(f"   KOSPI {data['KOSPI']['price']} ({_fs(data['KOSPI']['pct'], '+', '%')}) 컨디션 {data['KOSPI']['condition']} / "
          f"KOSDAQ {data['KOSDAQ']['price']} 컨디션 {data['KOSDAQ']['condition']} / "
          f"야간신호 {_fs(data['nightFutures']['bias'], '+', 'p')} ({data['nightFutures']['biasLabel']})")
    for mk in ('KOSPI', 'KOSDAQ'):
        print(f"   {mk} 지수 {data[mk]['date']} 출처: {data[mk].get('indexSrc')}")
    def _state(mk):
        m = data[mk]; fs, ms = srcs[mk]
        if fs == 'new':
            fl = f"새로 받음({m['flowsDate']}, pykrx)"
        elif fs == 'inherited':
            fl = (f"{m['flowsDate']} 값 이어받음 → " +
                  ('점수 반영' if m['flowsDate'] == m['date'] else '표시만, 점수 중립 50'))
        else:
            fl = '없음 (KRX_ID/KRX_PW 미설정 또는 거래 전 → 중립 추정)'
        mpn = len(m['map'] or [])
        mpt = (f"새로 받음 {mpn}종목" if ms == 'new' else
               f"{m['mapDate']} 값 이어받음 {mpn}종목" if ms == 'inherited' else '없음')
        return f"{mk} 수급 {fl} / 마켓맵 {mpt}"
    print(f"   수급(투자자별) 실데이터: {_state('KOSPI')}")
    print(f"                           {_state('KOSDAQ')}")

if __name__ == '__main__':
    main()
