"""Backtest da estratégia do bot.py (mesmas regras de pontuação, stop 1.5 ATR, alvo 2 ATR).
Uso: python backtest.py   (variáveis: DAYS, FEE_PCT, MAX_BARS, MIN_SCORE, SL_ATR, RR, SEND_TELEGRAM)
Apenas pesquisa/simulação; resultado passado não garante resultado futuro."""
import os
import time
import numpy as np
import pandas as pd
import bot

DAYS = int(os.getenv("DAYS", "90"))
FEE_PCT = float(os.getenv("FEE_PCT", "0.1"))      # custo por lado, em % (taxa + deslizamento)
MAX_BARS = int(os.getenv("MAX_BARS", "288"))      # tempo máximo no trade (288 x 5m = 24h)
MIN_SCORE = int(os.getenv("MIN_SCORE", "70"))
SL_ATR = bot.SL_ATR
TP_ATR = bot.SL_ATR * bot.RR
STEP_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000}[bot.INTERVAL]
COLS = ["open_time", "open", "high", "low", "close", "volume", "close_time",
        "quote_volume", "trades", "taker_buy_base", "taker_buy_quote", "ignore"]


def download(days):
    end = int(time.time() * 1000)
    cur = end - days * 86_400_000
    sources, rows = list(bot.SOURCES), []
    while cur < end:
        raw = None
        for url in list(sources):
            try:
                raw = bot.get_json(url, {"symbol": bot.SYMBOL, "interval": bot.INTERVAL,
                                         "startTime": cur, "endTime": end, "limit": 1000})
                sources.remove(url)
                sources.insert(0, url)   # lembra a fonte que funcionou
                break
            except Exception as e:
                print("Falha em", url, "->", e)
        if not raw:
            break
        rows += raw
        cur = raw[-1][0] + STEP_MS
        if len(raw) < 1000:
            break
        time.sleep(0.2)
    if not rows:
        raise RuntimeError("Não consegui baixar candles.")
    df = pd.DataFrame(rows, columns=COLS).drop_duplicates("open_time")
    for c in ["open", "high", "low", "close", "volume", "quote_volume",
              "taker_buy_base", "taker_buy_quote"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["open_time"] = pd.to_datetime(df["open_time"], unit="ms", utc=True)
    return df.dropna().sort_values("open_time").reset_index(drop=True)


def signals(d):
    """Mesmas regras do bot.score_last, calculadas para todas as velas de uma vez."""
    vol_ok = d.volume > d.vol_sma20
    long_s = (25 * (d.ema21 > d.ema50) * (d.ema50 > d.ema200) + 15 * (d.close > d.vwap)
              + 10 * d.rsi.between(52, 72) + 15 * vol_ok
              + 20 * d.sweep_low + 15 * d.bull_rejection)
    short_s = (25 * (d.ema21 < d.ema50) * (d.ema50 < d.ema200) + 15 * (d.close < d.vwap)
               + 10 * d.rsi.between(28, 48) + 15 * vol_ok
               + 20 * d.sweep_high + 15 * d.bear_rejection)
    side = np.where((long_s >= MIN_SCORE) & (long_s > short_s), 1,
                    np.where((short_s >= MIN_SCORE) & (short_s > long_s), -1, 0))
    return side, np.maximum(long_s, short_s)


def simulate(d):
    side, score = signals(d)
    o, h, l, c = (d[k].values for k in ("open", "high", "low", "close"))
    atr, t = d.atr.values, d.open_time.values
    n, i, trades = len(d), 210, []          # 210 velas de aquecimento (EMA200)
    while i < n - 2:
        if side[i] == 0 or np.isnan(atr[i]):
            i += 1
            continue
        s, a = int(side[i]), atr[i]
        entry = o[i + 1]                    # entra na abertura da vela seguinte ao sinal
        stop, target = entry - s * SL_ATR * a, entry + s * TP_ATR * a
        last, j, exit_p, why = min(i + MAX_BARS, n - 1), i + 1, None, "tempo"
        while j <= last:
            hit_stop = l[j] <= stop if s == 1 else h[j] >= stop
            hit_tp = h[j] >= target if s == 1 else l[j] <= target
            if hit_stop:                    # se stop e alvo na mesma vela, assume stop (conservador)
                exit_p, why = stop, "stop"
                break
            if hit_tp:
                exit_p, why = target, "alvo"
                break
            j += 1
        if exit_p is None:
            exit_p, j = c[last], last
        ret = s * (exit_p - entry) / entry * 100 - 2 * FEE_PCT
        risk_pct = SL_ATR * a / entry * 100
        trades.append({"entrada": pd.Timestamp(t[i + 1]), "lado": "LONG" if s == 1 else "SHORT",
                       "pontos": int(score[i]), "entrada_preco": round(entry, 2),
                       "saida_preco": round(exit_p, 2), "motivo": why,
                       "barras": j - i, "retorno_pct": round(ret, 3),
                       "R": round(ret / risk_pct, 3)})
        i = j + 1                           # uma posição por vez
    return pd.DataFrame(trades)


def stats(tr):
    if tr.empty:
        return "sem trades"
    wins, loss = tr[tr.retorno_pct > 0], tr[tr.retorno_pct <= 0]
    pf = wins.retorno_pct.sum() / abs(loss.retorno_pct.sum()) if len(loss) and loss.retorno_pct.sum() else float("inf")
    curve = tr.retorno_pct.cumsum()
    dd = (curve - curve.cummax()).min()
    return (f"{len(tr)} trades | acerto {len(wins)/len(tr)*100:.1f}% | R médio {tr.R.mean():.2f} | "
            f"fator de lucro {pf:.2f} | retorno {tr.retorno_pct.sum():.1f}% | pior queda {dd:.1f}%")


def main():
    df = download(DAYS)
    d = bot.add_indicators(df)
    tr = simulate(d)
    ini, fim = d.open_time.iloc[210], d.open_time.iloc[-1]
    hold = (d.close.iloc[-1] / d.close.iloc[210] - 1) * 100
    lines = [f"BACKTEST {bot.SYMBOL} {bot.INTERVAL} | {ini:%d/%m/%Y} a {fim:%d/%m/%Y} ({len(d)} velas)",
             f"Custo: {FEE_PCT}% por lado | pontuação mínima {MIN_SCORE} | stop {SL_ATR:g} ATR, alvo {TP_ATR:g} ATR (1:{bot.RR:g})",
             "TOTAL: " + stats(tr)]
    if not tr.empty:
        for lado in ("LONG", "SHORT"):
            lines.append(f"{lado}: " + stats(tr[tr.lado == lado]))
        lines.append("Saídas: " + ", ".join(f"{k} {v}" for k, v in tr.motivo.value_counts().items()))
    lines += [f"Comprar e segurar no período: {hold:.1f}%",
              "Retorno = soma dos retornos por trade (sem juros compostos), já com custos.",
              "Apenas simulação; resultado passado não garante resultado futuro."]
    msg = "\n".join(lines)
    print(msg)
    tr.to_csv("trades.csv", index=False)
    if os.getenv("SEND_TELEGRAM", "1") == "1":
        bot.send_telegram(msg)


if __name__ == "__main__":
    main()
