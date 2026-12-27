package store

import (
	"bytes"
	"testing"
)

func TestPut(t *testing.T) {
	var report bytes.Buffer
	s := New(&report)
	s.Put("a", "b")
	if value, ok := s.Get("a"); !ok || value != "b" {
		t.Fatalf("got %q, %v", value, ok)
	}
	if report.Len() == 0 {
		t.Fatal("nothing was reported")
	}
}
