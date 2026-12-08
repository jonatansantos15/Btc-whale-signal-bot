# BTC AI DAY TRADE V3

Projeto de pesquisa e simulação para BTCUSDT na Binance USDⓈ-M Futures.

## Arquivos
- `bot.py`: executa uma análise e encerra (adequado ao GitHub Actions).
- `backtest.py`: baixa candles históricos e simula uma estratégia básica.
- `dashboard.py`: painel Streamlit.
- `requirements.txt`: dependências.
- `.github/workflows/bot.yml`: execução agendada a cada 5 minutos.

## Segurança
Este projeto NÃO envia ordens à Binance. Não adicione chaves de API da Binance. O Telegram usa apenas `TELEGRAM_TOKEN` e `TELEGRAM_CHAT_ID` como GitHub Secrets.

## Backtest local
```bash
pip install -r requirements.txt
python backtest.py --days 90 --interval 5m --fee-bps 5 --slippage-bps 2
```
O resultado é uma pesquisa preliminar, não uma promessa de desempenho. Verifique taxas reais, funding, spread, slippage, liquidação e viés de seleção antes de qualquer conclusão.

## Dashboard
```bash
streamlit run dashboard.py
```
Para publicar o dashboard, use um serviço de hospedagem Streamlit ou equivalente. GitHub Actions não hospeda um painel web persistente.

## Limitações metodológicas atuais
- O sinal usa regras fixas e pesos experimentais; não é um modelo de IA treinado.
- A liquidez é aproximada por varreduras de máximas/mínimas; o histórico completo do order book não é reconstruído.
- O módulo on-chain identifica transferências grandes, não intenção de compra/venda.
- O backtest é uma primeira versão conservadora; não modela funding, liquidação, tamanho de posição, múltiplas saídas ou execução intrabar real. Se stop e alvo forem tocados na mesma vela, assume stop primeiro.
- Use dados fora da amostra e walk-forward antes de avaliar robustez.
