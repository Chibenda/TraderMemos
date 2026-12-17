# Experimental spot-market data provider

This development branch adds optional historical spot gold and forex data using the
Dukascopy public candle archive. Yahoo remains the default and remains the fallback
for instruments outside the supported spot list. This is a personal self-hosting
feature, not a market-data redistribution service.

## Enable in a development instance
Build the API from this branch (published upstream Docker images will not contain
this change), then set `TM_MARKET_DATA_PROVIDER=dukascopy` and restart the development
API. Do not expose credentials or personal exports in this repository. No provider
API key is required for the public historical candle archive.

Supported instruments include XAUUSD, XAGUSD, EURUSD, GBPUSD and selected major FX
pairs. Data is BID OHLC, not broker-specific fills, midpoint or ask data. H4 and daily
bars use the 17:00 America/New_York rollover. Minute-derived requests are capped at
93 days, hourly-derived requests at six years; use smaller windows when necessary.
Missing/archive-incomplete periods and provider outages are possible. The first
and last bars of an arbitrary interval request should be checked for partial coverage.
Never substitute GC futures for spot gold.

## Acceptance gates before deployment
- Run Go tests, including synthetic compressed archive decoding, invalid records
  and winter/summer H4 alignment.
- Verify a recent and older XAUUSD chart against independent spot data, checking
  price scale, times, missing candles and OHLC; verify major forex as well.
- Verify AAPL still uses Yahoo, and imported trade entry/exit times and original
  lot sizes remain unchanged.
- Replay a past trade in a separate test instance. Ensure no future bars are
  visible during replay and compare broker fills against the BID archive.
- Confirm rollback to the existing image and separately backed-up data.

The public datafeed candle archive paths/format are described in the
dukascopy-node ecosystem and are not guaranteed stable. Live archive access
has not been verified in the development environment. 
