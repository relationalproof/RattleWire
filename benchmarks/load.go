// One outstanding batch per connection. Check all replies in order.
package main

import (
	"bufio"
	"bytes"
	"crypto/rand"
	"crypto/sha1"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net"
	"os"
	"slices"
	"sync"
	"time"
)

func must(err error) {
	if err != nil {
		panic(err)
	}
}

func write(c net.Conn, data []byte) {
	n, err := c.Write(data)
	must(err)
	if n != len(data) {
		panic("short write")
	}
}

func upgrade(c net.Conn) {
	var nonce [16]byte
	rand.Read(nonce[:])
	key := base64.StdEncoding.EncodeToString(nonce[:])
	sum := sha1.Sum([]byte(key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"))
	token := base64.StdEncoding.EncodeToString(sum[:])
	write(c, []byte("GET /ws HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: "+key+"\r\nSec-WebSocket-Version: 13\r\n\r\n"))
	r := bufio.NewReader(c)
	for _, line := range []string{"HTTP/1.1 101 Switching Protocols", "Upgrade: websocket", "Connection: Upgrade", "Sec-WebSocket-Accept: " + token, ""} {
		got, err := r.ReadString('\n')
		must(err)
		if got != line+"\r\n" {
			panic(got)
		}
	}
}

// Construct the exact unmasked reply, including continuation and FIN
// bits. This reference workload counts logical messages, not windows.
func expectedEcho(payload []byte) []byte {
	var reply []byte
	for offset := 0; offset < len(payload); offset += 4096 {
		end := min(offset+4096, len(payload))
		n := end - offset
		op := byte(0)
		if offset == 0 {
			op = 2
		}
		if end == len(payload) {
			op |= 128
		}
		reply = append(reply, op, byte(min(n, 126)))
		if n > 125 {
			reply = binary.BigEndian.AppendUint16(reply, uint16(n))
		}
		reply = append(reply, payload[offset:end]...)
	}
	return reply
}

func maskedHeader(wire []byte, op byte, size int) int {
	wire[0] = op
	switch {
	case size <= 125:
		wire[1] = 128 | byte(size)
		return 2
	case size <= 65535:
		wire[1] = 254
		binary.BigEndian.PutUint16(wire[2:], uint16(size))
		return 4
	default:
		wire[1] = 255
		binary.BigEndian.PutUint64(wire[2:], uint64(size))
		return 10
	}
}

func client(port, size, batch int, duration time.Duration, fragmented bool) func() {
	c, err := net.DialTimeout("tcp4", fmt.Sprintf("127.0.0.1:%d", port), 3*time.Second)
	must(err)
	must(c.SetDeadline(time.Now().Add(duration + 15*time.Second)))
	req := []byte("GET /health HTTP/1.1\r\nHost: localhost\r\n\r\n")
	want := []byte("HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
	parts, fragmentSize, fragmentHead, firstByte := 1, size, 0, 2
	var data []byte
	if size != 0 {
		upgrade(c)
		data = make([]byte, size)
		rand.Read(data)
		want = expectedEcho(data)
		if size > 125 {
			firstByte = 4
		}
		opcodes := []byte{130}
		if fragmented {
			parts, fragmentSize = 2, size/2
			opcodes = []byte{2, 128}
		}
		var header [10]byte
		fragmentHead = maskedHeader(header[:], opcodes[0], fragmentSize)
		stride := fragmentHead + 4 + fragmentSize
		req = make([]byte, parts*stride)
		for i, opcode := range opcodes {
			header[0] = opcode
			copy(req[i*stride:], header[:fragmentHead])
		}
	}
	response, request := len(want), len(req)
	if batch > 1 {
		want = bytes.Repeat(want, batch)
		req = bytes.Repeat(req, batch)
	}
	masks := make([]byte, 4*batch*parts)
	var seq byte
	got := make([]byte, len(want))
	return func() {
		if size != 0 {
			rand.Read(masks)
			for j := 0; j < batch; j++ {
				seq++
				data[0] = seq
				want[j*response+firstByte] = seq
				for part := 0; part < parts; part++ {
					offset := j*request + part*(fragmentHead+4+fragmentSize) + fragmentHead
					wire := req[offset : offset+4+fragmentSize]
					k := 4 * (j*parts + part)
					mask := masks[k : k+4]
					copy(wire, mask)
					for i, b := range data[part*fragmentSize : (part+1)*fragmentSize] {
						wire[4+i] = b ^ mask[i&3]
					}
				}
			}
		}
		write(c, req)
		_, err := io.ReadFull(c, got)
		must(err)
		if !bytes.Equal(want, got) {
			panic("wrong echo")
		}
	}
}

// Each operation includes connect, a checked exchange, and teardown.
// Let the server close first so a trial can reuse client ports.
func fresh(port int, websocket bool) func() {
	address := fmt.Sprintf("127.0.0.1:%d", port)
	request := []byte("GET /health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
	want := []byte("HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
	if websocket {
		request = make([]byte, 70)
		request[0], request[1] = 130, 192
		want = make([]byte, 66)
		want[0], want[1] = 130, 64
		rand.Read(want[2:])
	}
	got := make([]byte, len(want))
	return func() {
		c, err := net.DialTimeout("tcp4", address, 3*time.Second)
		must(err)
		defer c.Close()
		must(c.SetDeadline(time.Now().Add(5 * time.Second)))
		if websocket {
			upgrade(c)
			rand.Read(request[2:6])
			want[2]++
			for i, b := range want[2:] {
				request[i+6] = b ^ request[2+(i&3)]
			}
		}
		write(c, request)
		_, err = io.ReadFull(c, got)
		must(err)
		if !bytes.Equal(got, want) {
			panic("wrong response")
		}
		if websocket {
			closeFrame := []byte{136, 128, 0, 0, 0, 0}
			rand.Read(closeFrame[2:])
			write(c, closeFrame)
			_, err = io.ReadFull(c, got[:2])
			must(err)
			if got[0] != 136 || got[1] != 0 {
				panic("bad close")
			}
		}
		n, err := c.Read(got[:1])
		if n != 0 || err != io.EOF {
			panic("expected EOF")
		}
	}
}

func main() {
	port := flag.Int("port", 0, "local server port")
	conns := flag.Int("c", 32, "connections")
	size := flag.Int("size", 64, "binary payload bytes, 0 for HTTP")
	batch := flag.Int("batch", 1, "messages per write, wait for all responses")
	duration := flag.Duration("time", 1500*time.Millisecond, "measurement window")
	fragmented := flag.Bool("fragmented", false, "send each WebSocket message as two equal masked fragments")
	reconnect := flag.Bool("reconnect", false, "connect for every exchange (HTTP or WS 64 bytes)")
	flag.Parse()
	if *fragmented && (*reconnect || *size < 2 || *size%2 != 0) {
		panic("fragmented mode requires persistent connections and even WebSocket payloads")
	}
	if *reconnect && (*batch != 1 || (*size != 0 && *size != 64)) {
		panic("reconnect supports only HTTP or WS 64 bytes, one at a time")
	}
	if *conns < 1 || *size < 0 || *size > 65536 || *duration <= 0 || *batch < 1 || *batch > 256 || *size > (1<<20) / *batch {
		panic("invalid load parameters")
	}
	var ready sync.WaitGroup
	ready.Add(*conns)
	start := make(chan struct{})
	results := make(chan []int64, *conns)
	var stop time.Time
	// perf measures the entire client lifetime, including warmup. Publish
	// each goroutine's count just once to avoid contention in the hot loop.
	warmup := make([]int, *conns)
	for index := range *conns {
		var next func()
		if *reconnect {
			next = fresh(*port, *size == 64)
		} else {
			next = client(*port, *size, *batch, *duration, *fragmented)
		}
		go func() {
			samples := make([]int64, 0, 1500000 / *conns)
			ready.Done()
			<-start
			warmed := 0
			for time.Now().Before(stop.Add(-*duration)) {
				next()
				warmed++
			}
			warmup[index] = warmed
			for {
				before := time.Now()
				if !before.Before(stop) {
					break
				}
				next()
				samples = append(samples, time.Since(before).Nanoseconds())
			}
			results <- samples
		}()
	}
	ready.Wait()
	stop = time.Now().Add(350*time.Millisecond + *duration)
	close(start)
	groups := make([][]int64, *conns)
	for i := range groups {
		groups[i] = <-results
	}
	elapsed := time.Since(stop.Add(-*duration)).Seconds()
	warmCount := 0
	for _, batches := range warmup {
		warmCount += batches * (*batch)
	}
	samples := slices.Concat(groups...)
	if len(samples) == 0 {
		fmt.Fprintln(os.Stderr, "no timed samples after warmup, increase -time")
		os.Exit(1)
	}
	slices.Sort(samples)
	quantile := func(q int) float64 { return float64(samples[(len(samples)*q-1)/100]) / 1000 }
	must(json.NewEncoder(os.Stdout).Encode(map[string]any{
		"fragmented": *fragmented, "batch": *batch, "batches": len(samples), "warmup_count": warmCount,
		"count": len(samples) * (*batch), "elapsed": elapsed, "rps": float64(len(samples)*(*batch)) / elapsed,
		"p50_us": quantile(50), "p95_us": quantile(95), "p99_us": quantile(99),
	}))
}
