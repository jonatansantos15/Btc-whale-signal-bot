"""Testa, a partir do GitHub, quais fontes de dados de 'grandes players' respondem.
Só leitura de dados públicos; não usa chaves nem faz ordens."""
import time
import requests
import bot

T = 15
ZERO = "0x0000000000000000000000000000000000000000"


def book(bids, asks, n=50):
    b = [(float(p), float(s)) for p, s in bids[:n]]
    a = [(float(p), float(s)) for p, s in asks[:n]]
    tb, ta = sum(s for _, s in b), sum(s for _, s in a)
    wall_b, wall_a = max(b, key=lambda x: x[1]), max(a, key=lambda x: x[1])
    return (f"compra {b[0][0]:,.1f} | venda {a[0][0]:,.1f} | compradores {tb / (tb + ta) * 100:.0f}% "
            f"dos {n} níveis | maior parede: compra {wall_b[0]:,.0f} ({wall_b[1]:.1f} BTC), "
            f"venda {wall_a[0]:,.0f} ({wall_a[1]:.1f} BTC)")


def p_binance_depth(d):
    return book(d["bids"], d["asks"])


def p_binance_ratio(d):
    x = d[-1]
    return f"long {float(x['longAccount']) * 100:.0f}% | short {float(x['shortAccount']) * 100:.0f}% (razão {x['longShortRatio']})"


def p_hl_book(d):
    bids, asks = d["levels"]
    return book([(x["px"], x["sz"]) for x in bids], [(x["px"], x["sz"]) for x in asks])


def p_hl_ctx(d):
    meta, ctxs = d
    i = [u["name"] for u in meta["universe"]].index("BTC")
    c = ctxs[i]
    return f"BTC funding {float(c['funding']) * 100:.4f}% | open interest {float(c['openInterest']):,.0f} BTC"


def p_hl_state(d):
    assert "marginSummary" in d
    return "endpoint de posições acessível (basta informar o endereço da carteira)"


def p_okx_book(d):
    x = d["data"][0]
    return book([(r[0], r[1]) for r in x["bids"]], [(r[0], r[1]) for r in x["asks"]])


def p_okx_ratio(d):
    ts, ratio = d["data"][0][:2]
    return f"razão long/short das contas: {float(ratio):.2f}"


def p_bybit_book(d):
    r = d["result"]
    return book(r["b"], r["a"])


def p_mempool(d):
    return f"{len(d)} transações recentes (já usado no robô)"


TESTS = [
    ("Binance spot: livro", "GET", "https://data-api.binance.vision/api/v3/depth",
     {"params": {"symbol": "BTCUSDT", "limit": 100}}, p_binance_depth),
    ("Binance futuros: livro", "GET", "https://fapi.binance.com/fapi/v1/depth",
     {"params": {"symbol": "BTCUSDT", "limit": 100}}, p_binance_depth),
    ("Binance futuros: top traders (posições)", "GET",
     "https://fapi.binance.com/futures/data/topLongShortPositionRatio",
     {"params": {"symbol": "BTCUSDT", "period": "5m", "limit": 1}}, p_binance_ratio),
    ("Hyperliquid: livro", "POST", "https://api.hyperliquid.xyz/info",
     {"json": {"type": "l2Book", "coin": "BTC"}}, p_hl_book),
    ("Hyperliquid: funding e open interest", "POST", "https://api.hyperliquid.xyz/info",
     {"json": {"type": "metaAndAssetCtxs"}}, p_hl_ctx),
    ("Hyperliquid: posições de carteira", "POST", "https://api.hyperliquid.xyz/info",
     {"json": {"type": "clearinghouseState", "user": ZERO}}, p_hl_state),
    ("OKX: livro", "GET", "https://www.okx.com/api/v5/market/books",
     {"params": {"instId": "BTC-USDT-SWAP", "sz": 50}}, p_okx_book),
    ("OKX: long/short das contas", "GET", "https://www.okx.com/api/v5/rubik/stat/contracts/long-short-account-ratio",
     {"params": {"ccy": "BTC", "period": "5m"}}, p_okx_ratio),
    ("Bybit: livro", "GET", "https://api.bybit.com/v5/market/orderbook",
     {"params": {"category": "linear", "symbol": "BTCUSDT", "limit": 50}}, p_bybit_book),
    ("mempool.space: baleias on-chain", "GET", "https://mempool.space/api/mempool/recent", {}, p_mempool),
]


def run_one(name, method, url, kw, parse):
    t0 = time.time()
    try:
        r = requests.request(method, url, timeout=T, **kw)
        if r.status_code != 200:
            return False, f"HTTP {r.status_code}", time.time() - t0
        return True, parse(r.json()), time.time() - t0
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:80]}", time.time() - t0


def main():
    lines = ["TESTE DE FONTES (rodando no GitHub)"]
    ok = 0
    for name, method, url, kw, parse in TESTS:
        good, info, dt = run_one(name, method, url, kw, parse)
        ok += good
        lines.append(f"{'✅' if good else '❌'} {name} ({dt:.1f}s)\n    {info}")
    lines.append(f"\n{ok} de {len(TESTS)} fontes responderam.")
    msg = "\n".join(lines)
    print(msg)
    bot.send_telegram(msg)


if __name__ == "__main__":
    main()
