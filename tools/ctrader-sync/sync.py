"""Single-account VPS sync. Run once per timer invocation."""
import datetime as dt
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import sys
import time
import urllib.request
import urllib.error

ROOT = Path(os.getenv("STATE_DIRECTORY", "."))
ENV = os.environ


def check(ok, message):
    if not ok:
        raise ValueError(message)


def save(path, data):
    temp = path.with_suffix(".tmp")
    with temp.open("w") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    temp.replace(path)


class Broker:
    def __init__(self, socket):
        self.socket = socket

    def ask(self, kind, **body):
        check(kind in (2100, 2102, 2149, 2173, 2112, 2114, 2116, 2121, 2133, 2179),
              "Unsupported request")
        time.sleep(.26)
        ident = secrets.token_hex(12)
        self.socket.send(json.dumps(dict(clientMsgId=ident, payloadType=kind, payload=body)))
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            item = json.loads(self.socket.recv())
            if item['payloadType'] in (50, 2142):
                raise RuntimeError("Broker rejected request " + str(kind))
            if item.get('clientMsgId') == ident:
                check(item['payloadType'] == kind + 1, "Unexpected response")
                return item['payload']
        raise TimeoutError()

    def login(self, account, mode):
        self.ask(2100, clientId=ENV['CLIENT_ID'], clientSecret=ENV['CLIENT_SECRET'])
        path = ROOT / 'tokens.json'
        token = json.loads(path.read_text())
        if time.time() + 600 >= token['expires']:
            new = self.ask(2173, refreshToken=token['refreshToken'])
            token = dict(accessToken=new['accessToken'], refreshToken=new['refreshToken'],
                         expires=time.time() + int(new['expiresIn']))
            save(path, token)
        auth = dict(accessToken=token['accessToken'])
        info = self.ask(2149, **auth)
        check(info.get('permissionScope') in (0, 'SCOPE_VIEW'), "Require view-only token")
        check(any(int(a['ctidTraderAccountId']) == account and a['isLive'] == (mode == 'live')
                  for a in info['ctidTraderAccount']), "Account or environment mismatch")
        self.ask(2102, ctidTraderAccountId=account, **auth)
        self.account = account

    def query(self, kind, **args):
        result = self.ask(kind, ctidTraderAccountId=self.account, **args)
        check(int(result['ctidTraderAccountId']) == self.account, "Wrong broker account")
        return result


def stamp(ms):
    return dt.datetime.fromtimestamp(int(ms)/1000, dt.timezone.utc).isoformat()


LEGACY_SYMBOLS = ('XAUUSD', 'EURUSD', 'GBPUSD', 'XAGUSD')


def convert(deals, symbol, size, position, quote_currency=None):
    check(isinstance(symbol, str) and bool(symbol.strip()) and size > 0, "Invalid contract")
    # Existing legacy entry point has no asset metadata. Do not expand it.
    if quote_currency is None:
        check(symbol in LEGACY_SYMBOLS, "Quote currency metadata required")
    else:
        check(isinstance(quote_currency,str) and bool(quote_currency.strip()), "Invalid quote currency")
    cross=quote_currency not in (None,'USD')
    # TraderMemos uses the forex type for lot-based cTrader imports.
    # Preserve the existing fill format and the actual broker contract multiplier.
    fills, balance, seen = [], 0, set()
    for d in sorted(deals, key=lambda x: (int(x['executionTimestamp']), int(x['dealId']))):
        if d['dealStatus'] not in (2, 3, 'FILLED', 'PARTIALLY_FILLED'):
            continue
        v, price = int(d['filledVolume']), float(d['executionPrice'])
        check(v > 0 and price > 0 and math.isfinite(price) and int(d['positionId']) == position,
              "Invalid fill")
        check(d['tradeSide'] in (1, 2, 'BUY', 'SELL'), "Invalid side")
        buy = d['tradeSide'] in (1, 'BUY')
        close = d.get('closePositionDetail')
        if close is not None:
            check(balance != 0 and buy != (balance > 0) and v <= abs(balance)
                  and int(close.get('closedVolume', v)) == v, "Incomplete position or reversal")
            if not cross:
                check(not int(close.get('pnlConversionFee', 0)), "Conversion fee needs review")
        else:
            check(not balance or buy == (balance > 0), "Unexpected position direction")
        balance += v if buy else -v
        key = (buy, round(v/size, 4), round(price, 6), int(d['executionTimestamp'])//1000)
        check(key not in seen, "Identical fills need review")
        seen.add(key)
        fee = int(d.get('commission', 0))
        swap = int((close or {}).get('swap', 0))
        fill=dict(symbol=symbol, instrument_type='forex', quantity=v/size,
                  multiplier=size/100, side='buy' if buy else 'sell', price=price,
                  executed_at=stamp(d['executionTimestamp']),
                  commission=abs(fee)/10**int(d['moneyDigits']) if fee else 0,
                  fees=-swap/10**int(close['moneyDigits']) if swap else 0)
        if cross and close is not None:
            check(all(k in close for k in ('entryPrice','grossProfit','quoteToDepositConversionRate','moneyDigits')),
                  "Missing broker conversion metadata: "+symbol)
            entry=float(close['entryPrice'])
            rate=float(close['quoteToDepositConversionRate'])
            digits=int(close['moneyDigits'])
            check(math.isfinite(entry) and entry>0 and math.isfinite(rate) and rate>0 and 0<=digits<=12,
                  "Invalid broker conversion metadata: "+symbol)
            gross=int(close['grossProfit'])/10**digits
            converted=(entry-price if buy else price-entry)*(v/100)*rate
            check(abs(converted-gross)<.015, "Broker converted gross P&L differs: "+symbol)
            conversion_fee=abs(int(close.get('pnlConversionFee',0)))/10**digits
            fill['fees']+=conversion_fee
            fill['details']=dict(broker_gross_pnl=str(gross),broker_fx_rate=str(rate),broker_pnl_currency='USD')
        fills.append(fill)
    check(fills, "No filled deals")
    return None if balance else dict(symbol=symbol, instrument_type='forex', fills=fills)


def upload(trade, target):
    boundary = secrets.token_hex(20)
    data = (f'--{boundary}\r\nContent-Disposition: form-data; name="account_id"\r\n\r\n{target}\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="broker.json"\r\n'
            'Content-Type: application/json\r\n\r\n' + json.dumps({'trades': [trade]}) +
            f'\r\n--{boundary}--\r\n').encode()
    request = urllib.request.Request('http://127.0.0.1:3000/api/v1/imports/commit', data,
        {'Content-Type': 'multipart/form-data; boundary=' + boundary,
         'Authorization': 'Bearer ' + ENV['TM_TOKEN']})
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with client.open(request, timeout=30) as response:
        result = json.load(response)
    check(not result.get('errors') and result['inserted'] == len(trade['fills'])
          and result['skipped'] == 0, "Import mismatch. Inspect journal before retrying")
    if any('broker_gross_pnl' in f.get('details',{}) for f in trade['fills']):
        # Confirm the live API really applied the converted amounts (old builds
        # silently ignore broker metadata). Leave the runner pending on failure.
        req=urllib.request.Request('http://127.0.0.1:3000/api/v1/trades?account_id='+target,
                                   headers={'Authorization':'Bearer '+ENV['TM_TOKEN']})
        with client.open(req,timeout=30) as response:
            rows=json.load(response)
        fills=trade['fills']
        def millis(value):
            return round(dt.datetime.fromisoformat(value.replace('Z','+00:00')).timestamp()*1000)
        opened=millis(fills[0]['executed_at'])
        closed=millis(fills[-1]['executed_at'])
        qty=sum(f['quantity'] for f in fills if f['side']==fills[0]['side'])
        matches=[t for t in rows if t['account_id']==target and t['symbol']==trade['symbol']
                 and t['status']=='closed' and t['direction']==('long' if fills[0]['side']=='buy' else 'short')
                 and millis(t['opened_at'])==opened and millis(t['closed_at'])==closed
                 and abs(t['qty_opened']-qty)<1e-8]
        check(len(matches)==1 and matches[0]['pnl_currency']=='USD'
              and abs(matches[0]['gross_pnl']-trade['gross_pnl'])<.005
              and abs(matches[0]['net_pnl']-trade['net_pnl'])<.005,
              "Converted journal P&L mismatch; inspect before retrying")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def sync(api, start, end, path, target, write):
    state = json.loads(path.read_text()) if path.exists() else dict(cursor=start, done={})
    check('pending' not in state, 'Unconfirmed upload. Reconcile pending position first')
    left = max(start, state['cursor'] - 300000)
    names = {int(x['symbolId']): x['symbolName'] for x in api.query(2114)['symbol']}
    while left < end:
        right = min(end, left + 86400000)
        while True:
            page = api.query(2133, fromTimestamp=left, toTimestamp=right, maxRows=500)
            if not page['hasMore']:
                break
            check(right > left, "Too many deals in one millisecond")
            right = (left + right)//2
        positions = {int(d['positionId']) for d in page.get('deal', [])
                     if d.get('closePositionDetail') is not None}
        for pos in sorted(positions):
            if str(pos) in state['done']:
                continue
            history = api.query(2179, positionId=pos)
            check(not history['hasMore'], "Incomplete broker history")
            deals = history['deal']
            sid, = {int(d['symbolId']) for d in deals}
            contract, = api.query(2116, symbolId=[sid])['symbol']
            check(int(contract['symbolId']) == sid, 'Wrong symbol')
            trade = convert(deals, names[sid], int(contract['lotSize']), pos)
            if not trade:
                continue
            digest = hashlib.sha256(json.dumps(trade, sort_keys=True).encode()).hexdigest()
            if write:
                state['pending'] = [str(pos), digest]
                save(path, state)
                upload(trade, target)
                del state['pending']
            else:
                print("Preview", trade['symbol'], [(x['side'], x['quantity']) for x in trade['fills']])
            state['done'][str(pos)] = digest
            if write:
                save(path, state)
        left = right + 1
        state['cursor'] = left
        if write:
            save(path, state)


def main():
    import websocket
    mode, account = ENV['MODE'], int(ENV['CT_ACCOUNT'])
    check(mode in ('demo', 'live'), 'Invalid mode')
    target = ENV['TM_ACCOUNT']
    check(target and target.replace('-', '').isalnum(), 'Invalid target')
    start = dt.datetime.fromisoformat(ENV['START_UTC'])
    check(start.utcoffset() == dt.timedelta(0), 'UTC offset required')
    socket = websocket.create_connection('wss://' + mode + '.ctraderapi.com:5036', timeout=7)
    try:
        api = Broker(socket)
        api.login(account, mode)
        deposit = api.query(2121)['trader']['depositAssetId']
        check(any(int(a['assetId']) == int(deposit) and a['name'] == 'USD'
                  for a in api.query(2112)['asset']), "USD account required")
        sync(api, int(start.timestamp()*1000), int(time.time()*1000)-60000,
             ROOT / f'{mode}-{account}-{target}.json', target, ENV.get('WRITE') == 'yes')
    finally:
        socket.close()


if __name__ == '__main__':
    os.umask(0o077)
    with (ROOT / 'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            main()
        except ValueError as error:
            sys.exit(str(error) if type(error) is ValueError else 'Invalid response')
        except Exception as error:
            sys.exit('Sync stopped: ' + type(error).__name__)
