"""Validate new closed-position imports without writing to TraderMemos."""
import datetime as dt
import json
from pathlib import Path
import sys
import websocket
from discover import request
from preview import select, read, closed_deals
from sync import convert


def collect(ws, account, start, end):
    symbols = {int(s['symbolId']):s for s in read(ws, account, 2114)['symbol']}
    assets = {int(a['assetId']):a['name'] for a in read(ws, account, 2112)['asset']}
    positions = sorted({int(x['positionId']) for x in closed_deals(ws, account, start, end)})
    for position in positions:
        history = read(ws, account, 2179, positionId=position)
        if history.get('hasMore'):
            raise RuntimeError('Position history incomplete')
        deals = history['deal']
        symbol_id, = set(int(d['symbolId']) for d in deals)
        contract, = read(ws, account, 2116, symbolId=[symbol_id])['symbol']
        if int(contract['symbolId']) != symbol_id:
            raise RuntimeError('Wrong symbol returned')
        light = symbols[symbol_id]
        name = light['symbolName']
        quote = assets.get(int(light.get('quoteAssetId', 0)))
        # Existing supported names are unambiguously USD quoted; retain
        # compatibility if the server omits their optional quoteAssetId.
        if quote is None and not light.get('quoteAssetId') and name in ('XAUUSD', 'EURUSD', 'GBPUSD', 'XAGUSD'):
            quote = 'USD'
        if quote is None:
            raise RuntimeError('Missing quote currency metadata: ' + name)
        trade = convert(deals, name, int(contract['lotSize']), position, quote)
        if not trade:
            print('Still open or partially closed; deferred')
            continue
        closing = [d for d in deals if 'closePositionDetail' in d]
        last = max(int(d['executionTimestamp']) for d in closing)
        if not start <= last <= end:
            continue
        gross = sum(int(d['closePositionDetail']['grossProfit']) /
                    10**int(d['closePositionDetail']['moneyDigits']) for d in closing)
        broker_commission = sum(abs(int(d['closePositionDetail'].get('commission',0))) /
                     10**int(d['closePositionDetail']['moneyDigits']) for d in closing)
        broker_swap = sum(int(d['closePositionDetail'].get('swap',0)) /
                     10**int(d['closePositionDetail']['moneyDigits']) for d in closing)
        calc = sum((1 if f['side']=='sell' else -1)*f['quantity']*f['price']*f['multiplier']
                   for f in trade['fills'])
        costs = sum(f['commission']+f['fees'] for f in trade['fills'])
        conversion_fee=0
        if quote != 'USD':
            # convert() independently verified each close against its historical FX rate.
            calc=sum(float(f['details']['broker_gross_pnl']) for f in trade['fills'] if 'details' in f)
            conversion_fee=sum(abs(int(d['closePositionDetail'].get('pnlConversionFee',0))) /
                               10**int(d['closePositionDetail']['moneyDigits']) for d in closing)
        expected = gross-broker_commission+broker_swap-conversion_fee
        matched = abs(calc-gross)<.015 and abs(calc-costs-expected)<.015
        if quote != 'USD':
            trade['gross_pnl']=round(gross,2)
            trade['net_pnl']=round(expected,2)
        yield position, trade, last, gross, broker_commission, broker_swap, calc-costs, matched


def main():
    cfg = json.loads(Path('/state/initial.json').read_text())
    ranges = dict(arg.split('=',1) for arg in sys.argv[1:])
    if not ranges:
        raise RuntimeError('At least one account and date required')
    end = int(dt.datetime.now(dt.timezone.utc).timestamp()*1000)-60000
    ws = websocket.create_connection('wss://live.ctraderapi.com:5036',timeout=15)
    try:
        request(ws,2100,{'clientId':cfg['clientId'],'clientSecret':cfg['clientSecret']})
        token={'accessToken':cfg['accessToken']}
        info=request(ws,2149,token)
        if info.get('permissionScope') not in (0,'SCOPE_VIEW'):
            raise RuntimeError('View-only access required')
        for suffix, account in select(info['ctidTraderAccount'],list(ranges)):
            start=dt.datetime.fromisoformat(ranges[suffix])
            if start.utcoffset()!=dt.timedelta(0):
                raise RuntimeError('Cutoff must be UTC')
            request(ws,2102,dict(ctidTraderAccountId=account,**token))
            print('Account ending',suffix)
            count=0
            for position,trade,last,gross,commission,swap,net,match in collect(ws,account,int(start.timestamp()*1000),end):
                count+=1
                print('  ',dt.datetime.fromtimestamp(last/1000,dt.timezone.utc).isoformat(),trade['symbol'],
                      [(f['side'],f['quantity'],f['price']) for f in trade['fills']])
                print(f'   Gross {gross:.2f} | broker commission {commission:.2f} | swap {swap:.2f} | calculated net {net:.2f} | {"MATCH" if match else "REVIEW"}')
            print('Closed positions validated:',count)
        print('No journal data changed.')
    finally:
        ws.close()


if __name__=='__main__':
    try:
        main()
    except Exception as e:
        raise SystemExit(str(e) if isinstance(e,(RuntimeError,ValueError)) else 'Validation failed: '+type(e).__name__)
