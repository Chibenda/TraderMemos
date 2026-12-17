import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
import sync


def deal(i, side, volume=200):
    row = dict(executionTimestamp=10000*i, dealId=i, positionId=7, symbolId=8,
               executionPrice=3000+i, filledVolume=volume, tradeSide=side,
               commission=-10, moneyDigits=2, dealStatus=2)
    if i > 1:
        row['closePositionDetail'] = dict(swap=-5, moneyDigits=2)
    return row


class Fake:
    def query(self, kind, **kw):
        return {2114: dict(symbol=[dict(symbolId=8, symbolName='XAUUSD')]),
                2116: dict(symbol=[dict(symbolId=8, lotSize=10000)]),
                2133: dict(hasMore=False, deal=[deal(2, 2)]),
                2179: dict(hasMore=False, deal=[deal(1, 1), deal(2, 2)])}[kind]


class Tests(unittest.TestCase):
    def test_lots(self):
        a, b = sync.convert([deal(1, 1), deal(2, 2)], 'XAUUSD', 10000, 7)['fills']
        self.assertEqual((a['quantity'], a['multiplier'], b['fees'], b['commission']),
                         (.02, 100, .05, .10))

    def test_dynamic_usd_contracts(self):
        for symbol, size in [('AUDUSD', 10000000), ('NZDUSD', 10000000),
                             ('NAS100', 100), ('US30', 1000), ('WTI', 100000)]:
            trade = sync.convert([deal(1, 1), deal(2, 2)], symbol, size, 7, 'USD')
            self.assertEqual(trade['symbol'], symbol)
            self.assertEqual(trade['fills'][0]['quantity'], 200 / size)
            self.assertEqual(trade['fills'][0]['multiplier'], size / 100)

    def test_cross_currency_and_missing_metadata(self):
        for quote in ('JPY', 'EUR', None):
            with self.assertRaises(ValueError):
                sync.convert([deal(1, 1), deal(2, 2)], 'USDJPY', 10000000, 7, quote)

    def test_existing_digest_compatible(self):
        rows = [deal(1, 1), deal(2, 2)]
        self.assertEqual(sync.convert(rows, 'XAUUSD', 10000, 7),
                         sync.convert(rows, 'XAUUSD', 10000, 7, 'USD'))

    def test_partial_short(self):
        rows = [deal(1, 2), deal(2, 1, 100)]
        self.assertIsNone(sync.convert(rows, 'EURUSD', 10000000, 7))
        self.assertEqual(sync.convert(rows+[deal(3, 1, 100)], 'EURUSD', 10000000, 7)['fills'][0]['side'], 'sell')

    @patch('sync.upload')
    def test_preview_and_restart(self, send):
        with tempfile.TemporaryDirectory() as d:
            args = Fake(), 0, 40000, Path(d)/'state.json', 'test'
            sync.sync(*args, False)
            send.assert_not_called()
            self.assertFalse(args[3].exists())
            sync.sync(*args, True)
            sync.sync(*args, True)
            send.assert_called_once()

    @patch('sync.upload', side_effect=TimeoutError)
    def test_timeout(self, send):
        with tempfile.TemporaryDirectory() as d:
            args = Fake(), 0, 40000, Path(d)/'state.json', 'test', True
            self.assertRaises(TimeoutError, sync.sync, *args)
            self.assertRaises(ValueError, sync.sync, *args)
            send.assert_called_once()
