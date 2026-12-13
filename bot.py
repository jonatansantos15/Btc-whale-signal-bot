import os
import sys
import json
import time
import requests
import pandas as pd
from datetime import datetime, timezone

SOURCES = [
    "https://fapi.binance.com/fapi/v1/klines",
    "https://data-api.binance.vision/api/v3/klines",
]
SYMBOL = os.getenv("SYMBOL", "BTCUSDT")
INTERVAL = os.getenv("INTERVAL", "5m")
LIMIT = int(os.getenv("KLINE_LIMIT", "300"))
MIN_BTC = float(os.getenv("MIN_BTC", "100"))
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
TIMEOUT = 20
STATE_FILE = os.getenv("STATE_FILE", "state.json")
MAX_TRADE_HOURS = float(os.getenv("MAX_TRADE_HOURS", "24"))
SL_ATR = float(os.getenv("SL_ATR", "2.0"))   # distância do stop, em ATRs
RR = float(os.getenv("RR", "3"))             # alvo = RR x distância do stop (1:3)
BANCA_USD = float(os.getenv("BANCA_USD", "70"))   # sua banca (simulada)
RISK_PCT = float(os.getenv("RISK_PCT", "2"))      # % da banca arriscada por operação
RISK_USD = BANCA_USD * RISK_PCT / 100             # $ perdidos se bater o stop
FEE_PCT = float(os.getenv("FEE_PCT", "0.1"))   # custo por lado (%), descontado do resultado

def get_json(url, params=None):
    r = requests.get(url, params=params, timeout=TIMEOUT,
                     headers={"User-Agent": "BTC-AI-Day-Trade-V3"})
    r.raise_for_status()
    return r.json()

def send_telegram(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("Telegram não configurado; alerta apenas no log.")
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    r = requests.post(url, data={"chat_id": TELEGRAM_CHAT_ID, "text": message},
                      timeout=TIMEOUT)
    r.raise_for_status()

def candles():
    raw, last_err = None, None
    for url in SOURCES:
        try:
            raw = get_json(url, {"symbol": SYMBOL, "interval": INTERVAL, "limit": LIMIT})
            print("Candles via:", url)
            break
        except Exception as e:
            last_err = e
            print("Falha em", url, "->", e)
    if raw is None:
        raise RuntimeError(f"Nenhuma fonte de candles respondeu: {last_err}")
    cols = ["open_time","open","high","low","close","volume","close_time",
            "quote_volume","trades","taker_buy_base","taker_buy_quote","ignore"]
    df = pd.DataFrame(raw, columns=cols)
    for c in ["open","high","low","close","volume","quote_volume",
              "taker_buy_base","taker_buy_quote"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["open_time"] = pd.to_datetime(df["open_time"], unit="ms", utc=True)
    return df.dropna().sort_values("open_time").reset_index(drop=True)

def add_indicators(df):
    d = df.copy()
    d["ema21"] = d.close.ewm(span=21, adjust=False).mean()
    d["ema50"] = d.close.ewm(span=50, adjust=False).mean()
    d["ema200"] = d.close.ewm(span=200, adjust=False).mean()
    delta = d.close.diff()
    gain, loss = delta.clip(lower=0), -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    avg_loss = loss.ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    rs = avg_gain / avg_loss.replace(0, float("nan"))
    d["rsi"] = 100 - (100 / (1 + rs))
    prev = d.close.shift(1)
    tr = pd.concat([(d.high-d.low), (d.high-prev).abs(),
                    (d.low-prev).abs()], axis=1).max(axis=1)
    d["atr"] = tr.ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    # VWAP intraday UTC, reset daily
    typical = (d.high + d.low + d.close) / 3
    day = d.open_time.dt.date
    pv = typical * d.volume
    d["vwap"] = pv.groupby(day).cumsum() / d.volume.groupby(day).cumsum().replace(0, float("nan"))
    d["vol_sma20"] = d.volume.rolling(20).mean()
    d["taker_buy_ratio"] = d.taker_buy_base / d.volume.replace(0, float("nan"))
    # Simple candle patterns and previous-session liquidity levels
    body = (d.close-d.open).abs()
    rng = (d.high-d.low).replace(0, float("nan"))
    lower_wick = d[["open","close"]].min(axis=1) - d.low
    upper_wick = d.high - d[["open","close"]].max(axis=1)
    d["bull_rejection"] = (lower_wick > body*1.5) & (d.close > d.open)
    d["bear_rejection"] = (upper_wick > body*1.5) & (d.close < d.open)
    d["prior_high"] = d.high.shift(1).rolling(20).max()
    d["prior_low"] = d.low.shift(1).rolling(20).min()
    d["sweep_low"] = (d.low < d.prior_low) & (d.close > d.prior_low)
    d["sweep_high"] = (d.high > d.prior_high) & (d.close < d.prior_high)
    return d

def score_last(d):
    # Use last fully closed candle; Binance's final row may still be forming.
    row = d.iloc[-2]
    long_score = 0
    short_score = 0
    reasons_long, reasons_short = [], []
    checks = [
        (row.ema21 > row.ema50 > row.ema200, 25, "EMAs alinhadas"),
        (row.close > row.vwap, 15, "preço acima da VWAP"),
        (row.rsi >= 52 and row.rsi <= 72, 10, "RSI comprador"),
        (pd.notna(row.vol_sma20) and row.volume > row.vol_sma20, 15, "volume acima da média"),
        (bool(row.sweep_low), 20, "varredura da mínima e recuperação"),
        (bool(row.bull_rejection), 15, "candle de rejeição comprador"),
    ]
    for ok, pts, label in checks:
        if bool(ok):
            long_score += pts
            reasons_long.append(label)
    checks = [
        (row.ema21 < row.ema50 < row.ema200, 25, "EMAs alinhadas para baixa"),
        (row.close < row.vwap, 15, "preço abaixo da VWAP"),
        (row.rsi >= 28 and row.rsi <= 48, 10, "RSI vendedor"),
        (pd.notna(row.vol_sma20) and row.volume > row.vol_sma20, 15, "volume acima da média"),
        (bool(row.sweep_high), 20, "varredura da máxima e rejeição"),
        (bool(row.bear_rejection), 15, "candle de rejeição vendedor"),
    ]
    for ok, pts, label in checks:
        if bool(ok):
            short_score += pts
            reasons_short.append(label)
    side, score, reasons = "NEUTRO", max(long_score, short_score), []
    if long_score >= 70 and long_score > short_score:
        side, score, reasons = "LONG", long_score, reasons_long
    elif short_score >= 70 and short_score > long_score:
        side, score, reasons = "SHORT", short_score, reasons_short
    return row, side, score, reasons

def whale_alert():
    # Mempool is Bitcoin on-chain data, not proof of exchange inflow/outflow or trade intent.
    data = get_json("https://mempool.space/api/mempool/recent")
    large = []
    for tx in data:
        btc = float(tx.get("value", 0)) / 100_000_000
        if btc >= MIN_BTC:
            large.append((btc, tx.get("txid", "")))
    return sorted(large, reverse=True)[:3]

HL_INFO = "https://api.hyperliquid.xyz/info"
HL_BOARD = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
HL_WALLETS = int(os.getenv("HL_WALLETS", "25"))                # quantas carteiras acompanhar
HL_MIN_EQUITY = float(os.getenv("HL_MIN_EQUITY", "1000000"))   # patrimônio mínimo da carteira (US$)

def hl_post(body):
    r = requests.post(HL_INFO, json=body, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()

def top_wallets(state):
    """Carteiras de maior lucro em 30 dias (ranking público da Hyperliquid); atualiza 1x por dia."""
    w = state.get("wallets") or {}
    try:
        age_h = (datetime.now(timezone.utc) - pd.Timestamp(w["updated"])).total_seconds() / 3600
    except Exception:
        age_h = 1e9
    if age_h < 24 and w.get("list"):
        return w["list"]
    r = requests.get(HL_BOARD, timeout=60)
    r.raise_for_status()
    data = r.json()
    rows = data["leaderboardRows"] if isinstance(data, dict) else data
    ranked = []
    for x in rows:
        try:
            equity = float(x["accountValue"])
            pnl = float(dict(x["windowPerformances"])["month"]["pnl"])
            addr = x["ethAddress"]
        except Exception:
            continue
        if equity >= HL_MIN_EQUITY and pnl > 0:
            ranked.append((pnl, addr))
    ranked.sort(reverse=True)
    lst = [a for _, a in ranked[:HL_WALLETS]]
    if lst:
        state["wallets"] = {"updated": datetime.now(timezone.utc).isoformat(), "list": lst}
    return lst

def btc_position(addr):
    st = hl_post({"type": "clearinghouseState", "user": addr})
    for p in st.get("assetPositions", []):
        pos = p.get("position", {})
        if pos.get("coin") == "BTC" and float(pos.get("szi", 0)) != 0:
            return {"addr": addr, "side": "LONG" if float(pos["szi"]) > 0 else "SHORT",
                    "usd": abs(float(pos.get("positionValue", 0))),
                    "entry": float(pos["entryPx"]) if pos.get("entryPx") else 0.0}
    return None

def hl_context(state):
    """Bloco de contexto da Hyperliquid para o alerta. Nunca derruba o robô: se falhar, volta vazio."""
    lines = ["Hyperliquid (contexto, não é sinal):"]
    try:
        bids, asks = hl_post({"type": "l2Book", "coin": "BTC"})["levels"]
        b, a = sum(float(x["sz"]) for x in bids), sum(float(x["sz"]) for x in asks)
        meta, ctxs = hl_post({"type": "metaAndAssetCtxs"})
        fund = float(ctxs[[u["name"] for u in meta["universe"]].index("BTC")]["funding"]) * 100
        lines.append(f"Livro: {b / (a + b) * 100:.0f}% compradores | Funding: {fund:+.4f}%/h")
    except Exception as e:
        print("Aviso: livro/funding da Hyperliquid indisponível:", e)
    try:
        addrs, found, checked = top_wallets(state), [], 0
        for ad in addrs:
            try:
                p = btc_position(ad)
            except Exception:
                continue
            checked += 1
            if p:
                found.append(p)
        if checked:
            n_long = sum(1 for p in found if p["side"] == "LONG")
            lines.append(f"Carteiras top (lucro 30d): {n_long} long | {len(found) - n_long} short | "
                         f"{checked - len(found)} sem BTC")
            for p in sorted(found, key=lambda p: -p["usd"])[:5]:
                lines.append(f"• {p['side']} ${p['usd'] / 1e6:.1f}M | entrada {p['entry']:,.0f} | "
                             f"{p['addr'][:6]}…{p['addr'][-4:]}")
    except Exception as e:
        print("Aviso: carteiras da Hyperliquid indisponíveis:", e)
    return "\n".join(lines) if len(lines) > 1 else ""

def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}

def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)

def check_trade(df, tr):
    """Confere se a operação aberta bateu no stop ou no alvo.
    Retorna (status, preço, horário, ambíguo) ou None se segue aberta."""
    opened = pd.Timestamp(tr["opened_at"])
    is_long = tr["side"] == "LONG"
    for _, c in df[df.open_time > opened].iterrows():
        hit_stop = c.low <= tr["stop"] if is_long else c.high >= tr["stop"]
        hit_tp = c.high >= tr["target"] if is_long else c.low <= tr["target"]
        if hit_stop:  # se stop e alvo na mesma vela, conta como stop (conservador)
            return "STOP", tr["stop"], c.open_time, bool(hit_tp)
        if hit_tp:
            return "TP", tr["target"], c.open_time, False
    age_h = (datetime.now(timezone.utc) - opened).total_seconds() / 3600
    if age_h >= MAX_TRADE_HOURS:
        return "TEMPO", float(df.close.iloc[-1]), df.open_time.iloc[-1], False
    return None

def money(x):
    return f"{'+' if x >= 0 else '-'}${abs(x):.2f}"

def result_numbers(tr, price):
    """Resultado líquido de custos: (% , R, valor em $)."""
    s = 1 if tr["side"] == "LONG" else -1
    pct = s * (price - tr["entry"]) / tr["entry"] * 100 - 2 * FEE_PCT
    risk_pct = abs(tr["entry"] - tr["stop"]) / tr["entry"] * 100
    r = pct / risk_pct
    return pct, r, r * RISK_USD

def scoreboard(hist):
    usd = [result_numbers(h, h["exit"])[2] for h in hist]
    wins = sum(1 for u in usd if u > 0)
    banca = BANCA_USD + sum(usd)
    return (f"Placar: {wins} ganhas | {len(usd) - wins} perdidas | Saldo: {money(sum(usd))}\n"
            f"Banca: ${BANCA_USD:g} -> ${banca:.2f} ({(banca / BANCA_USD - 1) * 100:+.1f}%)")

def close_message(tr, status, price, when, ambiguous, board):
    pct, r, usd = result_numbers(tr, price)
    titles = {"TP": "✅ TAKE PROFIT atingido", "STOP": "🛑 STOP LOSS atingido",
              "TEMPO": "⏱ Operação encerrada por tempo"}
    mins = max(int((when - pd.Timestamp(tr["opened_at"])).total_seconds() // 60), 0)
    msg = (f"{titles[status]} | {SYMBOL}\n"
           f"{tr['side']} | Entrada: {tr['entry']:.2f}\n"
           f"Saída: {price:.2f}\n"
           f"Resultado: {money(usd)} ({pct:+.2f}% | {r:+.2f}R), já com custos\n"
           f"Duração: {mins // 60}h{mins % 60:02d}min\n"
           f"{board}")
    if ambiguous:
        msg += "\nObs.: stop e alvo na mesma vela de 5m; contado como stop."
    return msg + "\nApenas pesquisa/simulação; não é recomendação nem ordem."

def summary_text(state):
    hist, tr = state.get("history", []), state.get("open")
    lines = [f"📊 RESUMO DAS OPERAÇÕES | {SYMBOL}"]
    if hist:
        usd = [result_numbers(h, h["exit"])[2] for h in hist]
        wins, losses = [u for u in usd if u > 0], [u for u in usd if u <= 0]
        n = len(usd)
        by = {k: sum(1 for h in hist if h["status"] == k) for k in ("TP", "STOP", "TEMPO")}
        lines += [f"Total: {n} operações",
                  f"Ganhadoras: {len(wins)} ({len(wins) / n * 100:.0f}%)",
                  f"Perdedoras: {len(losses)} ({len(losses) / n * 100:.0f}%)",
                  f"Take profit: {by['TP']} | Stop: {by['STOP']} | Por tempo: {by['TEMPO']}",
                  f"Total ganho: {money(sum(wins))}",
                  f"Total perdido: {money(sum(losses))}",
                  f"Saldo: {money(sum(usd))}",
                  f"Banca: ${BANCA_USD:g} -> ${BANCA_USD + sum(usd):.2f} "
                  f"({sum(usd) / BANCA_USD * 100:+.1f}%)"]
        if wins:
            lines.append(f"Ganho médio: {money(sum(wins) / len(wins))}")
        if losses:
            lines.append(f"Perda média: {money(sum(losses) / len(losses))}")
        if losses and sum(losses) < 0:
            lines.append(f"Fator de lucro: {sum(wins) / abs(sum(losses)):.2f}")
    else:
        lines.append("Nenhuma operação encerrada ainda.")
    if tr:
        lines.append(f"Em aberto: {tr['side']} | entrada {tr['entry']:.2f} | "
                     f"stop {tr['stop']:.2f} | alvo {tr['target']:.2f}")
    lines.append(f"Base: banca de ${BANCA_USD:g}, risco de {RISK_PCT:g}% (${RISK_USD:.2f}) por operação; "
                 f"custos de {FEE_PCT:g}% por lado já descontados.")
    lines.append("Apenas pesquisa/simulação; não é recomendação nem ordem.")
    return "\n".join(lines)

def main():
    if len(sys.argv) > 1 and sys.argv[1] == "contexto":
        text = hl_context(load_state()) or "Hyperliquid indisponível agora."
        print(text)
        send_telegram(text)
        return
    if len(sys.argv) > 1 and sys.argv[1] == "resumo":
        text = summary_text(load_state())
        print(text)
        send_telegram(text)
        return
    print(f"BTC AI DAY TRADE V3 | {SYMBOL} | {INTERVAL} | {datetime.now(timezone.utc).isoformat()}")
    df = add_indicators(candles())
    if len(df) < 205:
        raise RuntimeError("Histórico insuficiente para EMA200; aumente KLINE_LIMIT.")
    state = load_state()

    # 1) Se há operação aberta, só acompanha até bater stop/alvo (uma posição por vez).
    tr = state.get("open")
    if tr:
        res = check_trade(df, tr)
        if res is None:
            print(f"Operação {tr['side']} aberta desde {tr['opened_at']} "
                  f"(entrada {tr['entry']:.2f}, stop {tr['stop']:.2f}, alvo {tr['target']:.2f}). Aguardando.")
            return
        status, price, when, ambiguous = res
        pct, r, usd = result_numbers(tr, price)
        hist = (state.get("history", []) + [{**tr, "status": status, "exit": price,
                "exit_time": pd.Timestamp(when).isoformat(), "pct": round(pct, 3),
                "r": round(r, 3), "usd": round(usd, 2)}])[-200:]
        msg = close_message(tr, status, price, when, ambiguous, scoreboard(hist))
        print(msg)
        send_telegram(msg)
        state["history"], state["open"] = hist, None
        save_state(state)
        return

    # 2) Sem operação aberta: procura novo sinal.
    row, side, score, reasons = score_last(df)
    atr = float(row.atr) if pd.notna(row.atr) else 0.0
    entry = float(row.close)
    if side == "LONG":
        stop, target = entry - SL_ATR*atr, entry + SL_ATR*RR*atr
    elif side == "SHORT":
        stop, target = entry + SL_ATR*atr, entry - SL_ATR*RR*atr
    else:
        stop = target = None
    levels = ""
    if stop is not None:
        notional = RISK_USD / (abs(entry - stop) / entry)
        levels = (f"Stop teórico: {stop:.2f}\nTake profit teórico: {target:.2f}\n"
                  f"Risco: ${RISK_USD:.2f} ({RISK_PCT:g}% da banca de ${BANCA_USD:g})\n"
                  f"Posição para esse risco: ${notional:,.0f} (≈{notional / BANCA_USD:.1f}x a banca)\n")
    ctx = hl_context(state) if side in ("LONG", "SHORT") else ""
    ctx = ctx + "\n" if ctx else ""
    msg = (f"BTC AI DAY TRADE V3 | {SYMBOL}\n"
           f"Intervalo: {INTERVAL}\nSinal: {side} | Pontuação: {score}/100\n"
           f"Fechamento: {entry:.2f}\nRSI: {row.rsi:.1f} | ATR: {atr:.2f}\n"
           f"VWAP: {row.vwap:.2f}\n"
           f"{levels}"
           f"Confirmações: {', '.join(reasons) if reasons else 'Nenhuma'}\n"
           f"{ctx}"
           "Vou avisar quando bater o stop ou o alvo.\n"
           "Apenas pesquisa/simulação; não é recomendação nem ordem.")
    print(msg)
    if side not in ("LONG", "SHORT"):
        print("Sinal NEUTRO: nada enviado ao Telegram.")
        return
    send_telegram(msg)
    state["open"] = {"side": side, "entry": entry, "stop": stop, "target": target,
                     "score": int(score), "opened_at": row.open_time.isoformat()}
    save_state(state)
    try:
        whales = whale_alert()
        if whales:
            wmsg = "🐋 Grandes transações on-chain (não indicam compra/venda):\n" + "\n".join(
                f"{btc:.2f} BTC | https://mempool.space/tx/{txid}" for btc, txid in whales)
            print(wmsg)
            send_telegram(wmsg)
    except Exception as e:
        print("Aviso: módulo de baleias indisponível:", e)

if __name__ == "__main__":
    main()
