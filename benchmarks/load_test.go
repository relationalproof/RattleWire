package main

import (
	"bytes"
	"testing"
)

func TestMaskPayload(t *testing.T) {
	key := []byte{0x13, 0x5a, 0x91, 0xff}
	data := make([]byte, 4096)
	for i := range data {
		data[i] = byte(7*i + i/256)
	}
	original := bytes.Clone(data)
	for n := 0; n <= len(data); n++ {
		buf := make([]byte, n+2)
		maskPayload(buf[1:n+1], data[:n], key)
		if buf[0] != 0 || buf[n+1] != 0 || !bytes.Equal(data, original) {
			t.Fatalf("unexpected write at size %d", n)
		}
		for i, b := range original[:n] {
			if buf[i+1] != b^key[i%4] {
				t.Fatalf("incorrect mask at size %d, byte %d", n, i)
			}
		}
	}
}

// Isolate client-side masking from socket scheduling and server work.
func BenchmarkMask4096(b *testing.B) {
	data, dst := make([]byte, 4096), make([]byte, 4096)
	key := []byte{0x13, 0x5a, 0x91, 0xff}
	b.Run("byte", func(b *testing.B) {
		b.SetBytes(int64(len(data)))
		for n := 0; n < b.N; n++ {
			key[0] = byte(n)
			for i, x := range data {
				dst[i] = x ^ key[i&3]
			}
		}
	})
	b.Run("word", func(b *testing.B) {
		b.SetBytes(int64(len(data)))
		for n := 0; n < b.N; n++ {
			key[0] = byte(n)
			maskPayload(dst, data, key)
		}
	})
}
