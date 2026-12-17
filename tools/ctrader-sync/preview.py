"""Read-only broker preview; accepts confirmed login suffixes on command line."""
import datetime as dt
import json
import sys
import time
from pathlib import Path
import websocket
from discover import request


def select(accounts, suffixes):
    selected = []
    for suffix in suffixes:
        matches = [a for a in accounts if a.get('isLive') and
                   str(a.get('traderLogin', '')).endswith(suffix)]
        if len(matches) != 1:
            raise RuntimeError('Ambiguous or missing authorized account: ' + suffix)
        selected.append((suffix, int(matches[0]['ctidTraderAccountId'])))
    if len({i for _, i in selected}) != len(selected):
        raise RuntimeError('Account mapping repeated')
    return selected


def read(ws, account, kind, **payload):
    time.sleep(.26)
    result = request(ws, kind, dict(ctidTraderAccountId=account, **payload))
    if int(result['ctidTraderAccountId']) != account:
        raise RuntimeError('Unexpected account response')
    return result


def closed_deals(ws, account, start, end):
    seen = set()
    while start < end:
        right = min(end, start + 86400000)
        while True:
            try:
                page = read(ws, account, 2133, fromTimestamp=start, toTimestamp=right, maxRows=500)
            except RuntimeError:
                print("Rejected UTC window:", dt.datetime.fromtimestamp(start/1000, dt.timezone.utc).isoformat(),
                      "to", dt.datetime.fromtimestamp(right/1000, dt.timezone.utc).isoformat())
                raise
            if not page.get('hasMore', False):
                break
            if right - start <= 1:
                raise RuntimeError('History exceeds page limit')
            right = (start + right)//2
        for d in page.get('deal', []):
            if 'closePositionDetail' in d and int(d['dealId']) not in seen:
                seen.add(int(d['dealId']))
                yield d
        start = right


def render(d, names, contract, fallback):
    detail = d['closePositionDetail']
    size = int(contract['lotSize'])
    volume = int(detail.get('closedVolume', d['filledVolume']))
    if size <= 0:
        raise RuntimeError('Invalid contract lot size')
    scale = 10**int(detail.get('moneyDigits', fallback))
    when = dt.datetime.fromtimestamp(int(d['executionTimestamp'])/1000, dt.timezone.utc)
    gross = int(detail['grossProfit'])/scale
    swap = int(detail.get('swap', 0))/scale
    commission = int(detail.get('commission', 0))/scale
    print(f"{when.isoformat()} | {names[int(d['symbolId'])]} | lots {volume/size:g} | "
          f"entry {detail['entryPrice']} exit {d['executionPrice']} | "
          f"gross {gross:g} swap {swap:g} close commission {commission:g}")


def main():
    cfg = json.loads(Path('/state/initial.json').read_text())
    suffixes = sys.argv[1:]
    if not suffixes or any(len(x) != 4 or not x.isdigit() for x in suffixes):
        raise RuntimeError('Specify authorized login endings')
    ws = websocket.create_connection('wss://live.ctraderapi.com:5036', timeout=15)
    try:
        request(ws, 2100, {'clientId': cfg['clientId'], 'clientSecret': cfg['clientSecret']})
        token = {'accessToken': cfg['accessToken']}
        info = request(ws, 2149, token)
        if info.get('permissionScope') not in (0, 'SCOPE_VIEW'):
            raise RuntimeError('View-only permissions required')
        now = dt.datetime.now(dt.timezone.utc)
        end = int(now.timestamp()*1000) - 60000
        start = end - 7*86400000
        print('Preview range: last seven days (UTC); no journal writes')
        for suffix, account in select(info['ctidTraderAccount'], suffixes):
            request(ws, 2102, dict(ctidTraderAccountId=account, **token))
            trader = read(ws, account, 2121)['trader']
            assets = read(ws, account, 2112)['asset']
            currency = next((a['name'] for a in assets if int(a['assetId']) == int(trader['depositAssetId'])), 'Unknown')
            names = {int(s['symbolId']): s['symbolName'] for s in read(ws, account, 2114)['symbol']}
            deals = sorted(closed_deals(ws, account, start, end), key=lambda d:int(d['executionTimestamp']))
            print(f'Account ending {suffix} | currency {currency} | closing fills {len(deals)}')
            recent = deals[-5:]
            if recent:
                ids = sorted({int(d['symbolId']) for d in recent})
                contracts = {int(s['symbolId']):s for s in read(ws, account, 2116, symbolId=ids)['symbol']}
                for deal in recent:
                    render(deal, names, contracts[int(deal['symbolId'])], trader.get('moneyDigits', 2))
        print('Read-only preview complete. No journal data changed.')
    finally:
        ws.close()


if __name__ == '__main__':
    try:
        main()
    except RuntimeError as e:
        raise SystemExit(str(e))
    except Exception as e:
        raise SystemExit('Preview failed: ' + type(e).__name__)
