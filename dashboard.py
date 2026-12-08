import streamlit as st
import pandas as pd
import requests
from bot import candles, add_indicators, score_last, SYMBOL, INTERVAL

st.set_page_config(page_title="BTC AI Day Trade V3", page_icon="₿", layout="wide")
st.title("₿ BTC AI DAY TRADE V3")
st.caption("Painel de pesquisa — Binance USDⓈ-M Futures | sinais simulados, sem execução de ordens")
if st.button("Atualizar análise"):
    st.cache_data.clear()

@st.cache_data(ttl=60)
def load():
    d=add_indicators(candles())
    return d

try:
    d=load()
    row,side,score,reasons=score_last(d)
    a,b,c,dcol=st.columns(4)
    a.metric("BTCUSDT",f"${row.close:,.2f}")
    b.metric("Sinal",side)
    c.metric("Pontuação",f"{score}/100")
    dcol.metric("RSI",f"{row.rsi:.1f}")
    st.write("Confirmações:",", ".join(reasons) if reasons else "Nenhuma")
    st.line_chart(d.set_index("open_time")[["close","ema21","ema50","ema200","vwap"]].tail(250))
    st.line_chart(d.set_index("open_time")[["volume","vol_sma20"]].tail(100))
    st.caption(f"Última vela fechada: {row.open_time} | Símbolo: {SYMBOL} | Intervalo: {INTERVAL}")
except Exception as e:
    st.error(f"Não foi possível carregar os dados: {e}")
