using System;
using System.IO;
using System.Linq;
using System.Text.Json;
using cAlgo.API;

namespace cAlgo.Robots
{
    [Robot(TimeZone = TimeZones.UTC, AccessRights = AccessRights.None)]
    public class TraderMemosSync : Robot
    {
        protected override void OnStart()
        {
            if (RunningMode != cAlgo.API.RunningMode.RealTime) { Stop(); return; }
            Timer.Start(60);
            OnTimer();
        }

        protected override void OnTimer()
        {
            try
            {
                var path = "closed-" + Account.Number + ".json";
                var rows = History.Where(t => !Positions.Any(p => p.Id == t.PositionId))
                    .Select(t => new {
                        position = t.PositionId, deal = t.ClosingDealId,
                        symbol = t.SymbolName, buy = t.TradeType == TradeType.Buy,
                        entry = t.EntryPrice, exit = t.ClosingPrice,
                        opened = DateTime.SpecifyKind(t.EntryTime, DateTimeKind.Utc),
                        closed = DateTime.SpecifyKind(t.ClosingTime, DateTimeKind.Utc),
                        units = t.VolumeInUnits, size = Symbols.GetSymbol(t.SymbolName).LotSize,
                        commission = t.Commissions, swap = t.Swap, net = t.NetProfit
                    }).ToArray();
                var data = JsonSerializer.Serialize(new {
                    account = Account.Number, currency = Account.Asset.Name, rows
                });
                File.WriteAllText(path + ".tmp", data);
                File.Move(path + ".tmp", path, true);
                Print("Closed records: {0}. Snapshot: {1}", rows.Length, Path.GetFullPath(path));
            }
            catch (Exception e) { Print("Snapshot failed: {0}", e.Message); }
        }
    }
}
