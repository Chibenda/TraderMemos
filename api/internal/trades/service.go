package trades

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"math"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/tradermemos/api/internal/store"
)

type Service struct {
	q store.Querier
	// AfterRegroup, when set, runs after every successful Regroup — the single
	// seam that sees manual entry, edits, imports, and background syncs alike
	// (journal-alert evaluation hooks in here).
	AfterRegroup func(userID, accountID string)
}

func NewService(q store.Querier) *Service { return &Service{q: q} }

// Regroup rebuilds all trades for an account from its executions. Idempotent.
func (s *Service) Regroup(ctx context.Context, userID, accountID string) error {
	acc, err := s.q.GetAccount(ctx, store.GetAccountParams{ID: accountID, UserID: userID})
	if err != nil {
		return err
	}

	rows, err := s.q.ListExecutionsForAccount(ctx, store.ListExecutionsForAccountParams{UserID: userID, AccountID: accountID})
	if err != nil {
		return err
	}
	// partition by symbol+instrument[+lot|+option contract]
	groups := map[string][]Execution{}
	for _, r := range rows {
		lot := lotKeyFromDetails(r.Details)
		gross, rate, err := brokerCloseFromDetails(r.Details, acc.BaseCurrency)
		if err != nil { return err }
		key := partitionKey(r.Symbol, r.InstrumentType, r.Details)
		groups[key] = append(groups[key], Execution{
			ID: r.ID, Symbol: r.Symbol, InstrumentType: r.InstrumentType, Side: r.Side,
			Quantity: r.Quantity, Price: r.Price, Fees: r.Fees, Commission: r.Commission,
			ExecutedAt: r.ExecutedAt, Multiplier: r.Multiplier, LotKey: lot,
			Seq: seqFromDetails(r.Details), BrokerGrossPnl: gross, BrokerFXRate: rate,
		})
	}

	// Collect the whole regroup first, then write it in a handful of
	// set-at-a-time statements. Row-at-a-time here cost three round trips per
	// trade plus one per fill, which a hosted Postgres charges network latency for.
	keep := []string{}
	upserts := []store.UpsertTradeParams{}
	links := []store.LinkTradeExecutionParams{}
	for _, g := range groups {
		if err := validateBrokerGroup(g); err != nil { return err }
		for _, tr := range Group(g) {
			id := tr.ExecutionIDs[0] // opening fill = stable id
			upserts = append(upserts, toUpsertParams(id, userID, accountID, acc.BaseCurrency, tr))
			for _, eid := range tr.ExecutionIDs {
				links = append(links, store.LinkTradeExecutionParams{TradeID: id, ExecutionID: eid})
			}
			keep = append(keep, id)
		}
	}
	if err := store.BulkUpsertTrades(ctx, s.q, upserts); err != nil {
		return err
	}
	// Clear before linking: the links inserted below replace whatever the
	// previous grouping left behind for these trades.
	if err := store.BulkClearTradeExecutions(ctx, s.q, keep); err != nil {
		return err
	}
	if err := store.BulkLinkTradeExecutions(ctx, s.q, links); err != nil {
		return err
	}

	if len(keep) == 0 {
		err = s.q.DeleteTradesForAccount(ctx, store.DeleteTradesForAccountParams{UserID: userID, AccountID: accountID})
	} else {
		err = s.q.DeleteTradesNotInAccount(ctx, store.DeleteTradesNotInAccountParams{UserID: userID, AccountID: accountID, Keep: keep})
	}
	if err != nil {
		return err
	}
	if s.AfterRegroup != nil {
		s.AfterRegroup(userID, accountID)
	}
	return nil
}

func lotKeyFromDetails(details sql.NullString) string {
	if !details.Valid || details.String == "" {
		return ""
	}
	var m map[string]any
	if err := json.Unmarshal([]byte(details.String), &m); err != nil {
		return ""
	}
	if v, ok := m["lot"].(string); ok {
		return v
	}
	return ""
}

func seqFromDetails(details sql.NullString) int {
	if !details.Valid || details.String == "" {
		return 0
	}
	var m map[string]any
	if err := json.Unmarshal([]byte(details.String), &m); err != nil {
		return 0
	}
	switch v := m["seq"].(type) {
	case string:
		n, _ := strconv.Atoi(v)
		return n
	case float64:
		return int(v)
	}
	return 0
}

// partitionKey isolates overlapping same-symbol positions.
// Prefer explicit lot; OCC-style option symbols are already unique per contract;
// otherwise use right|strike|expiry (inferring call/put from the symbol when missing).
func partitionKey(symbol, instrumentType string, details sql.NullString) string {
	key := symbol + "|" + instrumentType
	if lot := lotKeyFromDetails(details); lot != "" {
		return key + "|" + lot
	}
	// OCC roots already encode expiry/right/strike — don't sub-split on sparse details
	// (one fill with option_right and one without would otherwise leave ghost OPEN trades).
	if instrumentType == "option" && looksLikeOCCOptionSymbol(symbol) {
		return key
	}
	if contract := contractKeyFromDetails(details, symbol, instrumentType); contract != "" {
		return key + "|" + contract
	}
	return key
}

func contractKeyFromDetails(details sql.NullString, symbol, instrumentType string) string {
	var right, strike, expiry string
	if details.Valid && details.String != "" {
		var m map[string]any
		if err := json.Unmarshal([]byte(details.String), &m); err == nil {
			str := func(k string) string {
				switch v := m[k].(type) {
				case string:
					return strings.TrimSpace(v)
				case float64:
					if v == float64(int64(v)) {
						return strconv.FormatInt(int64(v), 10)
					}
					return strconv.FormatFloat(v, 'f', -1, 64)
				default:
					return ""
				}
			}
			right = strings.ToLower(str("option_right"))
			strike = str("strike")
			expiry = str("expiry")
		}
	}
	if instrumentType == "option" && right != "call" && right != "put" {
		right = inferOptionRightFromSymbol(symbol)
	}
	if right == "" && strike == "" && expiry == "" {
		return ""
	}
	return right + "|" + strike + "|" + expiry
}

// looksLikeOCCOptionSymbol detects compact or spaced OCC roots (e.g. TSLA240119C00200000).
func looksLikeOCCOptionSymbol(symbol string) bool {
	return inferOptionRightFromSymbol(symbol) != "" && optionOCCDigitRun(symbol)
}

func optionOCCDigitRun(symbol string) bool {
	compact := strings.ToUpper(strings.ReplaceAll(strings.TrimSpace(symbol), " ", ""))
	// Need digits around the C/P marker (expiry yyymmdd + strike).
	for i := 1; i < len(compact)-1; i++ {
		ch := compact[i]
		if (ch == 'C' || ch == 'P') &&
			compact[i-1] >= '0' && compact[i-1] <= '9' &&
			compact[i+1] >= '0' && compact[i+1] <= '9' {
			return true
		}
	}
	return false
}

// inferOptionRightFromSymbol mirrors importer.InferOptionRight for regroup partitioning.
func inferOptionRightFromSymbol(symbol string) string {
	s := strings.TrimSpace(symbol)
	if s == "" {
		return ""
	}
	for part := range strings.FieldsSeq(s) {
		switch strings.ToLower(strings.TrimSpace(part)) {
		case "call":
			return "call"
		case "put":
			return "put"
		}
	}
	compact := strings.ToUpper(strings.ReplaceAll(s, " ", ""))
	if right := optionRightFromOCCMarker(compact); right != "" {
		return right
	}
	parts := strings.Fields(s)
	if len(parts) >= 2 {
		return optionRightFromOCCMarker(strings.ToUpper(parts[len(parts)-1]))
	}
	return ""
}

func optionRightFromOCCMarker(s string) string {
	upper := strings.ToUpper(s)
	for i := 1; i < len(upper)-1; i++ {
		ch := upper[i]
		prev, next := upper[i-1], upper[i+1]
		if ch == 'C' && prev >= '0' && prev <= '9' && next >= '0' && next <= '9' {
			return "call"
		}
		if ch == 'P' && prev >= '0' && prev <= '9' && next >= '0' && next <= '9' {
			return "put"
		}
	}
	return ""
}

// toUpsertParams maps the pure engine Trade (which uses *T for nullable fields)
// onto the sqlc-generated UpsertTradeParams (which uses sql.Null* for the same
// nullable columns).
func toUpsertParams(id, userID, accountID, pnlCurrency string, tr Trade) store.UpsertTradeParams {
	return store.UpsertTradeParams{
		ID:              id,
		UserID:          userID,
		AccountID:       accountID,
		Symbol:          tr.Symbol,
		InstrumentType:  tr.InstrumentType,
		Direction:       tr.Direction,
		Status:          tr.Status,
		OpenedAt:        tr.OpenedAt,
		ClosedAt:        nt(tr.ClosedAt),
		QtyOpened:       tr.QtyOpened,
		QtyRemaining:    tr.QtyRemaining,
		AvgEntryPrice:   tr.AvgEntryPrice,
		AvgExitPrice:    nf(tr.AvgExitPrice),
		GrossPnl:        nf(tr.GrossPnl),
		FeesTotal:       tr.FeesTotal,
		NetPnl:          nf(tr.NetPnl),
		PnlCurrency:     pnlCurrency,
		ReturnPct:       nf(tr.ReturnPct),
		RMultiple:       sql.NullFloat64{}, // derived from trade_journal.initial_risk at read time; null in the row
		TimeInTradeSecs: ni(tr.TimeInTradeSecs),
	}
}

func nf(p *float64) sql.NullFloat64 {
	if p == nil {
		return sql.NullFloat64{}
	}
	return sql.NullFloat64{Float64: *p, Valid: true}
}

func nt(p *time.Time) sql.NullTime {
	if p == nil {
		return sql.NullTime{}
	}
	return sql.NullTime{Time: *p, Valid: true}
}

func ni(p *int64) sql.NullInt64 {
	if p == nil {
		return sql.NullInt64{}
	}
	return sql.NullInt64{Int64: *p, Valid: true}
}

func brokerCloseFromDetails(details sql.NullString, currency string) (*float64, float64, error) {
	if !details.Valid || details.String == "" { return nil, 0, nil }
	var m map[string]any
	if err := json.Unmarshal([]byte(details.String), &m); err != nil { return nil, 0, nil }
	g, gok := m["broker_gross_pnl"]
	r, rok := m["broker_fx_rate"]
	c, cok := m["broker_pnl_currency"]
	if !gok && !rok && !cok { return nil, 0, nil }
	gs, gstr := g.(string)
	rs, rstr := r.(string)
	cs, cstr := c.(string)
	gross, ge := strconv.ParseFloat(gs, 64)
	rate, re := strconv.ParseFloat(rs, 64)
	if !gstr || !rstr || !cstr || ge != nil || re != nil || math.IsNaN(gross) ||
		math.IsInf(gross, 0) || math.IsNaN(rate) || math.IsInf(rate, 0) || rate <= 0 || cs != currency {
		return nil, 0, fmt.Errorf("invalid broker close P&L metadata or currency")
	}
	return &gross, rate, nil
}

// A broker-reported lot must have a complete set of closing-fill values.
// Reject missing/reversal legs rather than calculating unconverted P&L.
func validateBrokerGroup(fills []Execution) error {
	has := false
	for _, f := range fills { if f.BrokerGrossPnl != nil { has = true } }
	if !has { return nil }
	sort.SliceStable(fills, func(i,j int) bool {
		if fills[i].ExecutedAt.Equal(fills[j].ExecutedAt) { return fills[i].Seq < fills[j].Seq }
		return fills[i].ExecutedAt.Before(fills[j].ExecutedAt)
	})
	pos := 0.0
	for i, f := range fills {
		q := f.Quantity
		if f.Side == "sell" { q = -q }
		closing := abs(pos) > 1e-9 && ((pos > 0) != (q > 0))
		if closing != (f.BrokerGrossPnl != nil) || (closing && abs(q) > abs(pos)+1e-9) ||
			f.LotKey == "" || f.InstrumentType != "forex" || (i > 0 && abs(pos) < 1e-9) {
			return fmt.Errorf("incomplete broker close P&L lot")
		}
		pos += q
	}
	if abs(pos) > 1e-9 { return fmt.Errorf("broker close P&L lot not flat") }
	return nil
}
