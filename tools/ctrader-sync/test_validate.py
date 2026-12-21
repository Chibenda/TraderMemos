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
            with self.assertRaisesRegex(ValueError,'Missing broker conversion metadata'):
                list(collect(None,1,0,30000))

    @patch('validate.closed_deals')
    def test_audnzd_live_trade(self, closed):
        a=dict(dealId=1,positionId=7,symbolId=8,executionTimestamp=10000,
               executionPrice=1.20751,filledVolume=1800000,tradeSide=2,
               commission=-35,moneyDigits=2,dealStatus=2)
        b=dict(a,dealId=2,executionTimestamp=20000,executionPrice=1.20997,tradeSide=1)
        b['closePositionDetail']=dict(entryPrice=1.20751,grossProfit=-2371,swap=0,
          commission=-70,moneyDigits=2,closedVolume=1800000,
          quoteToDepositConversionRate=.53548,pnlConversionFee=0)
        closed.return_value=[b]
        def read(*args,**kwargs):
            kind=args[2]
            return {2114:dict(symbol=[dict(symbolId=8,symbolName='AUDNZD',quoteAssetId=3)]),
                    2112:dict(asset=[dict(assetId=3,name='NZD')]),
                    2179:dict(deal=[b,a],hasMore=False),
                    2116:dict(symbol=[dict(symbolId=8,lotSize=10000000)])}[kind]
        with patch('validate.read',side_effect=read):
            _,trade,_,gross,commission,_,net,matched=list(collect(None,1,0,30000))[0]
        self.assertTrue(matched)
        self.assertAlmostEqual(gross,-23.71)
        self.assertAlmostEqual(commission,.70)
        self.assertAlmostEqual(net,-24.41)
        self.assertEqual(trade['net_pnl'],-24.41)
        self.assertAlmostEqual(trade['fills'][0]['quantity'],.18)
        self.assertEqual(trade['fills'][1]['details']['broker_pnl_currency'],'USD')
        # Fee separate from gross; the actual user's deal has zero fee.
        b['closePositionDetail']['pnlConversionFee']=5
        with patch('validate.read',side_effect=read):
            result=list(collect(None,1,0,30000))[0]
        self.assertTrue(result[-1])
        self.assertAlmostEqual(result[-2],-24.46)
