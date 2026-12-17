"""Broker metadata and P&L reconciliation tests for the deployed worker."""
import unittest
from unittest.mock import patch
from validate import collect


def rows():
    a = dict(dealId=1, positionId=7, symbolId=8, executionTimestamp=10000,
             executionPrice=0.6500, filledVolume=100000, tradeSide=1,
             commission=-10, moneyDigits=2, dealStatus=2)
    b = dict(a, dealId=2, executionTimestamp=20000, executionPrice=0.6510, tradeSide=2)
    b['closePositionDetail'] = dict(grossProfit=100, commission=-20,
                                   swap=0, moneyDigits=2, closedVolume=100000)
    return a,b


def fake_read(quote='USD', symbol='AUDUSD', gross=100):
    a,b=rows()
    b['closePositionDetail']['grossProfit']=gross
    def read(ws, account, kind, **kwargs):
        return {2114:dict(symbol=[dict(symbolId=8,symbolName=symbol,quoteAssetId=3)]),
                2112:dict(asset=[dict(assetId=3,name=quote)]),
                2179:dict(deal=[a,b],hasMore=False),
                2116:dict(symbol=[dict(symbolId=8,lotSize=10000000)])}[kind]
    return read


class ValidateTests(unittest.TestCase):
    @patch('validate.closed_deals', return_value=[rows()[1]])
    def test_dynamic_reconciliation(self, _):
        with patch('validate.read', side_effect=fake_read()):
            _, trade, _, _, _, _, net, matched = list(collect(None,1,0,30000))[0]
        self.assertTrue(matched)
        self.assertAlmostEqual(net,.8)
        self.assertAlmostEqual(trade['fills'][0]['quantity'],.01)

    @patch('validate.closed_deals', return_value=[rows()[1]])
    def test_wrong_pnl_fails(self, _):
        with patch('validate.read', side_effect=fake_read(gross=200)):
            self.assertFalse(list(collect(None,1,0,30000))[0][-1])

    @patch('validate.closed_deals', return_value=[rows()[1]])
    def test_non_usd_fails_closed(self, _):
        with patch('validate.read', side_effect=fake_read('JPY','USDJPY')):
            with self.assertRaisesRegex(RuntimeError,'Non-USD'):
                list(collect(None,1,0,30000))
