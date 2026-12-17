package marketdata

import (
	"bytes"
	"context"
	"encoding/binary"
	"math"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/stretchr/testify/require"
	"github.com/ulikunitz/xz/lzma"
)

func TestDukaSymbol(t *testing.T) {
	s, scale := dukaSymbol(Request{Symbol:"XAUUSDm", InstrumentType:"forex"})
	require.Equal(t,"XAUUSD",s)
	require.Equal(t,1000.0,scale)
	s, _ = dukaSymbol(Request{Symbol:"GC=F", InstrumentType:"future"})
	require.Empty(t,s)
}

func TestDukaFourHourNYAlignment(t *testing.T) {
	ny, err := time.LoadLocation("America/New_York")
	require.NoError(t,err)
	for _, tc := range []struct{input, want string}{
		{"2026-01-15T16:15:00Z","2026-01-15T14:00:00Z"},
		{"2026-07-15T16:15:00Z","2026-07-15T13:00:00Z"},
		{"2026-01-15T05:15:00Z","2026-01-15T02:00:00Z"},
	} {
		tm, err := time.Parse(time.RFC3339,tc.input)
		require.NoError(t,err)
		b, err := dukaBucket(tm,"240",ny)
		require.NoError(t,err)
		require.Equal(t,tc.want,b.Format(time.RFC3339))
	}
}

func dukaRecord(offset uint32, open, close, low, high uint32) []byte {
	r := make([]byte,24)
	for i,v := range []uint32{offset,open,close,low,high,math.Float32bits(1)} {
		binary.BigEndian.PutUint32(r[i*4:i*4+4],v)
	}
	return r
}

func TestDukascopyHistoricalFourHour(t *testing.T) {
	month := time.Date(2026,1,1,0,0,0,0,time.UTC)
	from := time.Date(2026,1,15,14,0,0,0,time.UTC)
	offset := uint32(from.Sub(month)/time.Second)
	var compressed bytes.Buffer
	w, err := lzma.NewWriter(&compressed)
	require.NoError(t,err)
	for i, row := range [][4]uint32{
		{3000000,3001000,2999000,3002000},
		{3001000,3003000,3000000,3004000},
		{3003000,3002000,2998000,3005000},
		{3002000,3006000,3001000,3007000},
	} {
		_,err := w.Write(dukaRecord(offset+uint32(i*3600),row[0],row[1],row[2],row[3]))
		require.NoError(t,err)
	}
	require.NoError(t,w.Close())
	server := httptest.NewServer(http.HandlerFunc(func(rw http.ResponseWriter,r *http.Request) {
		if r.URL.Path != "/XAUUSD/2026/00/BID_candles_hour_1.bi5" {
			http.Error(rw,"unexpected archive path",http.StatusBadRequest)
			return
		}
		_,_ = rw.Write(compressed.Bytes())
	}))
	defer server.Close()
	p := NewDukascopyProvider()
	p.BaseURL = server.URL
	bars,err := p.FetchBars(context.Background(),Request{Symbol:"XAUUSD",InstrumentType:"forex",Interval:"240",From:from,To:from.Add(4*time.Hour)})
	require.NoError(t,err)
	require.Equal(t,[]Bar{{Time:from.Unix(),Open:3000,High:3007,Low:2998,Close:3006,Volume:4}},bars)
}

func TestDukaMalformedRecords(t *testing.T) {
	start := time.Date(2026,1,1,0,0,0,0,time.UTC)
	_,err := decodeDukaBars([]byte{1},start,start.AddDate(0,0,1),1000,true)
	require.Error(t,err)
	_,err = decodeDukaBars(dukaRecord(1,3000000,3001000,2999000,3002000),start,start.AddDate(0,0,1),1000,true)
	require.Error(t,err)
}
