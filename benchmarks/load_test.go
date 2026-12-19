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
