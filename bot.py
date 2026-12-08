import os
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

def main():
    print(f"BTC AI DAY TRADE V3 | {SYMBOL} | {INTERVAL} | {datetime.now(timezone.utc).isoformat()}")
    df = add_indicators(candles())
    if len(df) < 205:
        raise RuntimeError("Histórico insuficiente para EMA200; aumente KLINE_LIMIT.")
    row, side, score, reasons = score_last(df)
    atr = float(row.atr) if pd.notna(row.atr) else 0.0
    entry = float(row.close)
    if side == "LONG":
        stop, target = entry - 1.5*atr, entry + 2.0*atr
    elif side == "SHORT":
        stop, target = entry + 1.5*atr, entry - 2.0*atr
    else:
        stop = target = None
    levels = ("" if stop is None else
              f"Stop teórico: {stop:.2f}\nTake profit teórico: {target:.2f}\n")
    msg = (f"BTC AI DAY TRADE V3 | {SYMBOL}\n"
           f"Intervalo: {INTERVAL}\nSinal: {side} | Pontuação: {score}/100\n"
           f"Fechamento: {entry:.2f}\nRSI: {row.rsi:.1f} | ATR: {atr:.2f}\n"
           f"VWAP: {row.vwap:.2f}\n"
           f"{levels}"
           f"Confirmações: {', '.join(reasons) if reasons else 'Nenhuma'}\n"
           "Apenas pesquisa/simulação; não é recomendação nem ordem.")
    print(msg)
    if side not in ("LONG", "SHORT"):
        print("Sinal NEUTRO: nada enviado ao Telegram.")
        return
    send_telegram(msg)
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
