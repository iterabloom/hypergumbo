// Package store keeps strings by key and says what it did on a writer.
package store

import (
	"fmt"
	"io"
	"sync"
)

// DefaultName is the name of the store a program opens first.
const DefaultName = "main"

// Count is how many values every store of the process holds.
var Count int

// Keeper is what a caller needs of a store.
type Keeper interface {
	Put(key, value string)
	Get(key string) (string, bool)
}

// Store is a Keeper that holds its values in memory.
type Store struct {
	mu    sync.Mutex
	items map[string]string
	out   io.Writer
}

// New returns an empty store that reports on out.
func New(out io.Writer) *Store {
	return &Store{items: map[string]string{}, out: out}
}

// Put keeps value under key.
func (s *Store) Put(key, value string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.items[key] = value
	Count++
	s.log("put", key)
}

// Get returns the value kept under key.
func (s *Store) Get(key string) (string, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	value, ok := s.items[key]
	return value, ok
}

func (s *Store) log(verb, key string) {
	fmt.Fprintf(s.out, "%s %s", verb, key)
	s.out.Write([]byte("\n"))
}
