package marketdata

import (
	"context"
	"math"
	"os"
	"testing"
	"time"

	"github.com/stretchr/testify/require"
)

// This is a temporary development-branch acceptance gate. It requires access
// to the real external archive and must not be permanently enabled in normal
// CI (provider outages should not break unrelated changes).
func TestDukascopyLiveArchive(t *testing.T) {
	if os.Getenv("GITHUB_ACTIONS") != "true" && os.Getenv("TM_DUKASCOPY_LIVE_TEST") != "1" {
		t.Skip("set TM_DUKASCOPY_LIVE_TEST=1 to exercise the external archive")
	}
	for _, window := range []string{
		"2026-01-15T14:00:00Z",
		"2026-07-15T13:00:00Z",
	} {
		t.Run(window, func(t *testing.T) {
			from, err := time.Parse(time.RFC3339, window)
			require.NoError(t, err)
			to := from.Add(4 * time.Hour)
			ctx, cancel := context.WithTimeout(context.Background(), 75*time.Second)
			defer cancel()
			p := NewDukascopyProvider()
			req := Request{Symbol: "XAUUSD", InstrumentType: "forex", Interval: "1", From: from, To: to}
			minute, err := p.FetchBars(ctx, req)
			require.NoError(t, err, "XAUUSD M1 public archive")
			require.GreaterOrEqual(t, len(minute), 200, "expected a substantially complete four-hour market window")
			require.LessOrEqual(t, len(minute), 240)
			require.Equal(t, from.Unix(), minute[0].Time)
			require.Equal(t, to.Add(-time.Minute).Unix(), minute[len(minute)-1].Time)
			hi, lo := minute[0].High, minute[0].Low
			for i, b := range minute {
				require.Greater(t, b.Low, 1000.0, "check spot gold scale")
				require.Less(t, b.High, 10000.0, "check spot gold scale")
				if i > 0 { require.Greater(t, b.Time, minute[i-1].Time) }
				hi = math.Max(hi, b.High)
				lo = math.Min(lo, b.Low)
			}
			req.Interval = "240"
			h4, err := p.FetchBars(ctx, req)
			require.NoError(t, err, "XAUUSD H1 archive rolled up to H4")
			require.Len(t, h4, 1)
			require.Equal(t, from.Unix(), h4[0].Time)
			require.InDelta(t, minute[0].Open, h4[0].Open, 0.15)
			require.InDelta(t, hi, h4[0].High, 0.15)
			require.InDelta(t, lo, h4[0].Low, 0.15)
			require.InDelta(t, minute[len(minute)-1].Close, h4[0].Close, 0.15)
			t.Logf("XAUUSD %s: %d M1 candles, H4 %+v", window, len(minute), h4[0])
		})
	}
}
