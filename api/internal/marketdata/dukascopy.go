package marketdata

import (
	"bytes"
	"context"
	"encoding/binary"
	"fmt"
	"io"
	"math"
	"net/http"
	"strings"
	"time"
	_ "time/tzdata"

	"github.com/ulikunitz/xz/lzma"
)

// DukascopyProvider uses the historical BID candle archive for supported spot
// instruments. Other instruments stay on Yahoo. No futures alias is used for
// spot metals. Archive availability and broker price differences are expected.
type DukascopyProvider struct {
	Client *http.Client
	BaseURL string
	Other Provider
}

func NewDukascopyProvider() *DukascopyProvider {
	return &DukascopyProvider{
		Client: &http.Client{Timeout: 20 * time.Second},
		BaseURL: "https://datafeed.dukascopy.com/datafeed",
		Other: NewYahooProvider(),
	}
}

func (p *DukascopyProvider) Name() string { return "dukascopy+yahoo" }

func (p *DukascopyProvider) NameFor(req Request) string {
	if symbol, _ := dukaSymbol(req); symbol != "" { return "dukascopy-bid" }
	if p.Other != nil { return p.Other.Name() }
	return p.Name()
}

func dukaSymbol(req Request) (string, float64) {
	if req.InstrumentType != "" && req.InstrumentType != "forex" && req.InstrumentType != "stock" {
		return "", 0
	}
	s := strings.ToUpper(strings.TrimSpace(req.Symbol))
	s = strings.TrimSuffix(s, "=X")
	s = strings.ReplaceAll(strings.ReplaceAll(s, "/", ""), "_", "")
	// Recognize explicit broker suffixes but never rewrite unrelated symbols.
	if i := strings.IndexByte(s, '.'); i > 0 { s = s[:i] }
	switch s {
	case "XAUUSD", "XAGUSD", "USDJPY", "EURJPY", "GBPJPY", "AUDJPY":
		return s, 1000
	case "XAUUSDM":
		return "XAUUSD", 1000
	case "XAGUSDM":
		return "XAGUSD", 1000
	case "EURUSD", "GBPUSD", "AUDUSD", "NZDUSD", "USDCAD", "USDCHF", "EURGBP", "EURAUD", "GBPAUD":
		return s, 100000
	default:
		return "", 0
	}
}

func (p *DukascopyProvider) FetchBars(ctx context.Context, req Request) ([]Bar, error) {
	sym, scale := dukaSymbol(req)
	if sym == "" {
		if p.Other == nil { return nil, fmt.Errorf("dukascopy: unsupported symbol %q", req.Symbol) }
		return p.Other.FetchBars(ctx, req)
	}
	if !req.To.After(req.From) { return nil, fmt.Errorf("dukascopy: invalid date range") }
	ny, err := time.LoadLocation("America/New_York")
	if err != nil { return nil, err }
	from, err := dukaBucket(req.From, req.Interval, ny)
	if err != nil { return nil, err }
	minute := req.Interval == "1" || req.Interval == "5" || req.Interval == "15" || req.Interval == "30"
	if minute && req.To.Sub(from) > 93*24*time.Hour {
		return nil, fmt.Errorf("dukascopy: intraday request exceeds 93 days; use smaller windows")
	}
	if !minute && req.To.Sub(from) > 6*366*24*time.Hour {
		return nil, fmt.Errorf("dukascopy: hourly-derived request exceeds six years")
	}
	start := from.UTC()
	if minute {
		start = time.Date(start.Year(), start.Month(), start.Day(), 0, 0, 0, 0, time.UTC)
	} else {
		start = time.Date(start.Year(), start.Month(), 1, 0, 0, 0, 0, time.UTC)
	}
	out := []Bar{}
	for cursor := start; cursor.Before(req.To); {
		if err := ctx.Err(); err != nil { return nil, err }
		next := cursor.AddDate(0, 1, 0)
		path := fmt.Sprintf("%s/%04d/%02d/BID_candles_hour_1.bi5", sym, cursor.Year(), int(cursor.Month())-1)
		if minute {
			next = cursor.AddDate(0, 0, 1)
			path = fmt.Sprintf("%s/%04d/%02d/%02d/BID_candles_min_1.bi5", sym, cursor.Year(), int(cursor.Month())-1, cursor.Day())
		}
		bars, err := p.fetchFile(ctx, path, cursor, next, scale, minute)
		if err != nil { return nil, err }
		for _, bar := range bars {
			t := time.Unix(bar.Time, 0)
			if t.Before(from) || !t.Before(req.To) { continue }
			bucket, err := dukaBucket(t, req.Interval, ny)
			if err != nil { return nil, err }
			bar.Time = bucket.Unix()
			n := len(out)
			if n != 0 && out[n-1].Time == bar.Time {
				b := &out[n-1]
				b.High = math.Max(b.High, bar.High)
				b.Low = math.Min(b.Low, bar.Low)
				b.Close = bar.Close
				b.Volume += bar.Volume
			} else {
				out = append(out, bar)
			}
		}
		cursor = next
	}
	return out, nil
}

// Fixed intraday bars use UTC except H4, whose boundaries are anchored to
// the New York 17:00 forex trading-day rollover (DST aware).
func dukaBucket(t time.Time, interval string, ny *time.Location) (time.Time, error) {
	switch interval {
	case "1": return t.UTC().Truncate(time.Minute), nil
	case "5": return t.UTC().Truncate(5*time.Minute), nil
	case "15": return t.UTC().Truncate(15*time.Minute), nil
	case "30": return t.UTC().Truncate(30*time.Minute), nil
	case "60": return t.UTC().Truncate(time.Hour), nil
	}
	local := t.In(ny)
	roll := time.Date(local.Year(), local.Month(), local.Day(), 17, 0, 0, 0, ny)
	if local.Before(roll) { roll = roll.AddDate(0, 0, -1) }
	switch interval {
	case "240":
		h := (local.Hour()+24-17)%24
		return time.Date(local.Year(), local.Month(), local.Day(), local.Hour()-h%4, 0, 0, 0, ny).UTC(), nil
	case "D": return roll.UTC(), nil
	case "W": return roll.AddDate(0, 0, -int(roll.Weekday())).UTC(), nil
	case "M":
		// Monthly bars follow calendar months in the trading-day clock.
		tradingDay := roll.AddDate(0, 0, 1)
		return time.Date(tradingDay.Year(), tradingDay.Month(), 1, 17, 0, 0, 0, ny).AddDate(0, 0, -1).UTC(), nil
	default: return time.Time{}, fmt.Errorf("dukascopy: unsupported interval %q", interval)
	}
}

func (p *DukascopyProvider) fetchFile(ctx context.Context, path string, start, end time.Time, scale float64, minute bool) ([]Bar, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, strings.TrimRight(p.BaseURL, "/")+"/"+path, nil)
	if err != nil { return nil, err }
	resp, err := p.Client.Do(req)
	if err != nil { return nil, err }
	defer resp.Body.Close()
	if resp.StatusCode == http.StatusNotFound || resp.StatusCode == http.StatusNoContent { return nil, nil }
	if resp.StatusCode != http.StatusOK { return nil, fmt.Errorf("dukascopy archive: %s", resp.Status) }
	// Daily M1 and monthly H1 files are small. Bound both compressed and
	// decompressed data so a malformed archive cannot consume unlimited memory.
	const inputLimit = 2 << 20
	raw, err := io.ReadAll(io.LimitReader(resp.Body, inputLimit+1))
	if err != nil { return nil, err }
	if len(raw) == 0 { return nil, nil }
	if len(raw) > inputLimit { return nil, fmt.Errorf("dukascopy: compressed candle file too large") }
	reader, err := (lzma.ReaderConfig{DictCap: 32 << 20}).NewReader(bytes.NewReader(raw))
	if err != nil { return nil, fmt.Errorf("dukascopy decode: %w", err) }
	const outputLimit = 24 * 1500
	data, err := io.ReadAll(io.LimitReader(reader, outputLimit+1))
	if err != nil { return nil, err }
	if len(data) > outputLimit { return nil, fmt.Errorf("dukascopy: decompressed candle file too large") }
	return decodeDukaBars(data, start, end, scale, minute)
}

// Archive record: offset seconds, open, close, low, high, volume (big endian).
func decodeDukaBars(data []byte, start, end time.Time, scale float64, minute bool) ([]Bar, error) {
	if len(data)%24 != 0 || scale <= 0 { return nil, fmt.Errorf("dukascopy: malformed candle records") }
	period := uint32(3600)
	if minute { period = 60 }
	bars := make([]Bar, 0, len(data)/24)
	var previous uint32
	for i := 0; i < len(data); i += 24 {
		r := data[i:i+24]
		offset := binary.BigEndian.Uint32(r[:4])
		if offset%period != 0 || int64(offset) >= int64(end.Sub(start)/time.Second) || (i != 0 && offset <= previous) {
			return nil, fmt.Errorf("dukascopy: invalid candle timestamp")
		}
		previous = offset
		price := func(pos int) float64 { return float64(binary.BigEndian.Uint32(r[pos:pos+4]))/scale }
		o, c, l, h := price(4), price(8), price(12), price(16)
		v := float64(math.Float32frombits(binary.BigEndian.Uint32(r[20:24])))
		if o == 0 && c == 0 && l == 0 && h == 0 { continue }
		if l <= 0 || h < math.Max(o,c) || l > math.Min(o,c) || math.IsNaN(v) || math.IsInf(v,0) || v < 0 {
			return nil, fmt.Errorf("dukascopy: invalid candle OHLCV")
		}
		bars = append(bars, Bar{Time:start.Unix()+int64(offset), Open:o, High:h, Low:l, Close:c, Volume:v})
	}
	return bars, nil
}
