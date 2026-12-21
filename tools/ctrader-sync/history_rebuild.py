"""Read-only complete ledger audit of the two existing broker journals."""
import collections
from decimal import Decimal, ROUND_HALF_UP
import fcntl
import json
import os
import sys
import time
import websocket
from cash_preview import ROOT, DAY, TYPES, stamp, cash_rows, amount, get
from discover import request
from preview import read
from enrollment import account_id, live_account
from sync import save
from validate import collect

TARGETS = {
    '9234': 'IC Markets Raw',
    '7477': 'Pepperstone Raw',
}
CENT = Decimal('0.01')


def cents(value):
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def balance(trader):
    digits = int(trader['moneyDigits'])
    if not 0 <= digits <= 12:
        raise RuntimeError('Invalid balance precision')
    return Decimal(int(trader['balance'])).scaleb(-digits)


def check_flat(ws, account):
    info = read(ws, account, 2124)
    if info.get('position'):
        raise RuntimeError('Open positions exist; wait until closed before rebuilding')


def harvest(ws, account, m, token, end):
    journal = get(token, 'accounts/' + m['target'])
    if journal['id'] != m['target'] or journal['base_currency'] != 'USD' or journal['name'] != TARGETS[m['suffix']]:
        raise RuntimeError('Wrong journal')
    trader = read(ws, account, 2121)['trader']
    assets = read(ws, account, 2112)['asset']
    if not any(int(a['assetId']) == int(trader['depositAssetId']) and a['name'] == 'USD' for a in assets):
        raise RuntimeError('USD broker account required')
    reg = int(trader.get('registrationTimestamp') or 0)
    if not 0 < reg < end:
        raise RuntimeError('Broker registration timestamp unavailable or invalid')
    check_flat(ws, account)
    initial = balance(trader)
    print('\n===', journal['name'], '(ending', m['suffix'] + ') ===', flush=True)
    print('Account registered:', stamp(reg), '| Audit until:', stamp(end), flush=True)
    print('Current broker balance:', initial, 'USD', flush=True)
    print('Reading full cash history...', flush=True)
    cash = []
    special = collections.Counter()
    cash_total = deposits = withdrawals = Decimal(0)
    for row in cash_rows(ws, account, reg, end):
        kind = TYPES.get(row['operationType'])
        delta = amount(row, trader)
        if kind is None:
            special[str(row['operationType'])] += 1
        elif kind == 'deposit' and delta > 0:
            deposits += delta
        elif kind == 'withdrawal' and delta < 0:
            withdrawals -= delta
        else:
            raise RuntimeError('Unexpected cash operation sign')
        cash_total += delta
        cash.append(dict(id=str(row['balanceHistoryId']), kind=kind,
                         operation=row['operationType'], amount=str(delta),
                         timestamp=int(row['changeBalanceTimestamp'])))
        print('Cash:', stamp(row['changeBalanceTimestamp']), kind or 'other', delta, flush=True)
    positions = {}
    left = reg
    print('Reading full closed-position history...', flush=True)
    while left < end:
        right = min(end, left + 60 * DAY)
        for pos, trade, last, gross, commission, swap, net, match in collect(ws, account, left, right):
            expected = cents(trade['net_pnl']) if 'net_pnl' in trade else cents(Decimal(str(gross)) - Decimal(str(commission)) + Decimal(str(swap)))
            exact = match and cents(net) == expected
            entry = dict(position=str(pos), last=last, trade=trade, broker_net=str(expected),
                         journal_net=str(cents(net)), match=exact)
            if str(pos) in positions and positions[str(pos)] != entry:
                raise RuntimeError('Position changed during history retrieval')
            positions[str(pos)] = entry
        print('  Through', stamp(right), '| closed positions:', len(positions), flush=True)
        left = right
    check_flat(ws, account)
    final = read(ws, account, 2121)['trader']
    if balance(final) != initial or final.get('balanceVersion') != trader.get('balanceVersion'):
        raise RuntimeError('Broker balance changed during audit; repeat while inactive')
    trades = sorted(positions.values(), key=lambda x: (x['last'], x['position']))
    net_total = sum((Decimal(x['broker_net']) for x in trades), Decimal(0))
    reconstructed = cents(cash_total + net_total)
    difference = cents(initial) - reconstructed
    mismatches = sum(not x['match'] for x in trades)
    ready = not (special or mismatches or difference)
    print('Deposits:', deposits, '| Withdrawals:', withdrawals, flush=True)
    print('Other cash operation types:', dict(special), flush=True)
    print('Closed positions:', len(trades), '| Net trading P&L:', net_total, flush=True)
    print('Trade P&L mismatches:', mismatches, flush=True)
    print('Reconstructed balance:', reconstructed, '| Broker balance:', cents(initial), flush=True)
    print('Difference:', difference, '|', 'MATCH' if ready else 'REVIEW REQUIRED', flush=True)
    return dict(source=account, target=m['target'], suffix=m['suffix'], registration=reg,
                end=end, currency='USD', cash=cash, trades=trades, ready=ready,
                broker_balance=str(initial), reconstructed=str(reconstructed),
                balance_version=final.get('balanceVersion'))


def main():
    cfg = json.loads((ROOT/'initial.json').read_text())
    mapping = json.loads((ROOT/'mapping.json').read_text())
    selected = [m for m in mapping['mappings'] if m['suffix'] in TARGETS]
    if len(selected) != len(TARGETS) or {m['suffix'] for m in selected} != set(TARGETS):
        raise RuntimeError('Expected two journal mappings not found; no changes')
    for m in selected:
        path = ROOT / f"sync-{m['source']}-{m['target']}.json"
        if path.exists() and 'pending' in json.loads(path.read_text()):
            raise RuntimeError('Unconfirmed existing import; resolve first')
    ws = websocket.create_connection('wss://live.ctraderapi.com:5036', timeout=15)
    try:
        request(ws, 2100, {'clientId':cfg['clientId'], 'clientSecret':cfg['clientSecret']})
        if time.time()+600 >= cfg.get('expires',0):
            fresh = request(ws, 2173, {'refreshToken':cfg['refreshToken']})
            cfg.update(accessToken=fresh['accessToken'], refreshToken=fresh['refreshToken'],
                       expires=time.time()+int(fresh['expiresIn']))
            save(ROOT/'initial.json', cfg)
        token = {'accessToken':cfg['accessToken']}
        info = request(ws, 2149, token)
        if info.get('permissionScope') not in (0, 'SCOPE_VIEW'):
            raise RuntimeError('View-only authorization required')
        end = int(time.time()*1000)-60000
        results = []
        for m in selected:
            account = account_id(live_account(info['ctidTraderAccount'], m))
            request(ws, 2102, dict(ctidTraderAccountId=account, **token))
            results.append(harvest(ws, account, m, mapping['token'], end))
        ready = all(a['ready'] for a in results)
        save(ROOT/'rebuild-history.json', dict(ready=ready, accounts=results, generated_at=int(time.time()*1000)))
        print('\nHistory saved privately on VPS. No journal writes.', flush=True)
        print('AUDIT MATCHED' if ready else 'AUDIT NEEDS REVIEW', flush=True)
    finally:
        ws.close()


if __name__ == '__main__':
    os.umask(0o077)
    try:
        with (ROOT/'runner.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB)
            main()
    except Exception as e:
        sys.exit(str(e) if isinstance(e, RuntimeError) else 'History audit stopped: '+type(e).__name__)
