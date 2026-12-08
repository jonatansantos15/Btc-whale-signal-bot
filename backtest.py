import argparse
import requests
import pandas as pd
import numpy as np

BASE = "https://fapi.binance.com"

def fetch(symbol="BTCUSDT", interval="5m", days=90):
    end = pd.Timestamp.now(tz="UTC")
    start = end - pd.Timedelta(days=days)
    rows, cursor = [], int(start.timestamp()*1000)
    end_ms = int(end.timestamp()*1000)
    while cursor < end_ms:
        r = requests.get(f"{BASE}/fapi/v1/klines",
                         params={"symbol":symbol,"interval":interval,
                                 "startTime":cursor,"limit":1500}, timeout=30)
        r.raise_for_status()
        batch = r.json()
        if not batch: break
        rows.extend(batch)
        cursor = batch[-1][0] + 1
        if len(batch) < 2: break
    cols=["open_time","open","high","low","close","volume","close_time",
          "quote_volume","trades","taker_buy_base","taker_buy_quote","ignore"]
    d=pd.DataFrame(rows,columns=cols).drop_duplicates("open_time")
    for c in ["open","high","low","close","volume","quote_volume","taker_buy_base"]:
        d[c]=pd.to_numeric(d[c],errors="coerce")
    d["open_time"]=pd.to_datetime(d.open_time,unit="ms",utc=True)
    return d.dropna().sort_values("open_time").reset_index(drop=True)

def indicators(d):
    d=d.copy()
    d["ema21"]=d.close.ewm(span=21,adjust=False).mean()
    d["ema50"]=d.close.ewm(span=50,adjust=False).mean()
    d["ema200"]=d.close.ewm(span=200,adjust=False).mean()
    delta=d.close.diff()
    ag=delta.clip(lower=0).ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    al=(-delta.clip(upper=0)).ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    d["rsi"]=100-100/(1+ag/al.replace(0,np.nan))
    prev=d.close.shift()
    tr=pd.concat([(d.high-d.low),(d.high-prev).abs(),(d.low-prev).abs()],axis=1).max(axis=1)
    d["atr"]=tr.ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    day=d.open_time.dt.date
    tp=(d.high+d.low+d.close)/3
    d["vwap"]=(tp*d.volume).groupby(day).cumsum()/d.volume.groupby(day).cumsum().replace(0,np.nan)
    d["volma"]=d.volume.rolling(20).mean()
    body=(d.close-d.open).abs()
    lw=d[["open","close"]].min(axis=1)-d.low
    uw=d.high-d[["open","close"]].max(axis=1)
    d["bull_rej"]=(lw>body*1.5)&(d.close>d.open)
    d["bear_rej"]=(uw>body*1.5)&(d.close<d.open)
    d["ph"]=d.high.shift().rolling(20).max()
    d["pl"]=d.low.shift().rolling(20).min()
    d["sweep_low"]=(d.low<d.pl)&(d.close>d.pl)
    d["sweep_high"]=(d.high>d.ph)&(d.close<d.ph)
    return d

def run(d, fee_bps=5, slippage_bps=2):
    # Conservative single-position simulation. Signal at candle close, enter next open.
    # Stops/targets use ATR from signal candle; if both touched in one candle, stop wins.
    trades=[]
    position=None
    cost=(fee_bps+slippage_bps)/10000
    for i in range(205,len(d)-1):
        r=d.iloc[i]
        nxt=d.iloc[i+1]
        if position:
            side=position["side"]
            stop_hit=(nxt.low<=position["stop"]) if side=="LONG" else (nxt.high>=position["stop"])
            target_hit=(nxt.high>=position["target"]) if side=="LONG" else (nxt.low<=position["target"])
            exit_price=None; reason=None
            if stop_hit:
                exit_price=position["stop"]; reason="STOP"
            elif target_hit:
                exit_price=position["target"]; reason="TARGET"
            elif i-position["entry_i"]>=24:
                exit_price=float(nxt.open); reason="TIME"
            if exit_price is not None:
                gross=(exit_price/position["entry"]-1)*(1 if side=="LONG" else -1)
                net=gross-2*cost
                trades.append({"side":side,"entry_time":position["time"],"exit_time":nxt.open_time,
                               "entry":position["entry"],"exit":exit_price,"net_pct":net*100,"reason":reason})
                position=None
        if position is None:
            long_score=(25*(r.ema21>r.ema50>r.ema200)+15*(r.close>r.vwap)+
                        10*(52<=r.rsi<=72)+15*(r.volume>r.volma)+
                        20*bool(r.sweep_low)+15*bool(r.bull_rej))
            short_score=(25*(r.ema21<r.ema50<r.ema200)+15*(r.close<r.vwap)+
                         10*(28<=r.rsi<=48)+15*(r.volume>r.volma)+
                         20*bool(r.sweep_high)+15*bool(r.bear_rej))
            side="LONG" if long_score>=70 and long_score>short_score else (
                 "SHORT" if short_score>=70 and short_score>long_score else None)
            if side and pd.notna(r.atr) and r.atr>0:
                entry=float(nxt.open)
                if side=="LONG": stop,target=entry-1.5*r.atr,entry+2*r.atr
                else: stop,target=entry+1.5*r.atr,entry-2*r.atr
                position={"side":side,"entry":entry,"stop":float(stop),"target":float(target),
                          "entry_i":i+1,"time":nxt.open_time}
    t=pd.DataFrame(trades)
    if t.empty:
        print("Nenhuma operação gerada. Isso não prova que a estratégia não funcione; revise período e parâmetros.")
        return
    wins=t[t.net_pct>0]
    losses=t[t.net_pct<=0]
    gross_profit=wins.net_pct.sum()
    gross_loss=abs(losses.net_pct.sum())
    equity=(1+t.net_pct/100).cumprod()
    dd=(equity/equity.cummax()-1).min()*100
    print(f"Operações: {len(t)}")
    print(f"Win rate: {len(wins)/len(t)*100:.2f}%")
    print(f"Profit factor: {gross_profit/gross_loss if gross_loss else float('inf'):.2f}")
    print(f"Retorno composto: {(equity.iloc[-1]-1)*100:.2f}%")
    print(f"Max drawdown (sequência de trades): {dd:.2f}%")
    print(f"Resultado médio por trade: {t.net_pct.mean():.4f}%")
    t.to_csv("trades.csv",index=False)
    print("Detalhes salvos em trades.csv")

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--days",type=int,default=90)
    p.add_argument("--interval",default="5m")
    p.add_argument("--fee-bps",type=float,default=5)
    p.add_argument("--slippage-bps",type=float,default=2)
    a=p.parse_args()
    data=indicators(fetch(interval=a.interval,days=a.days))
    run(data,a.fee_bps,a.slippage_bps)
