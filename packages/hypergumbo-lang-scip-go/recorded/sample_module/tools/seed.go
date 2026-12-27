// Command seed fills a store with a few values.
package main

import (
	"os"

	"example.com/sample/store"
)

func main() {
	s := store.New(os.Stderr)
	seed(s)
}

func seed(k store.Keeper) {
	k.Put(store.DefaultName, "1")
}
