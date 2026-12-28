// Command app keeps its arguments in a store and prints the report.
package main

import (
	"bytes"
	"fmt"
	"os"
	"strings"

	"example.com/sample/store"
)

type named struct {
	*store.Store
	name string
}

func main() {
	var report bytes.Buffer
	s := store.New(&report)
	run(s, os.Args[1:])
	first := named{Store: s, name: store.DefaultName}
	first.Put("name", first.name)
	os.Stdout.WriteString(report.String())
}

func run(k store.Keeper, args []string) {
	for _, arg := range args {
		k.Put(strings.ToUpper(arg), arg)
	}
	f, err := os.Open("extra.txt")
	if err != nil {
		fmt.Println(err.Error())
		return
	}
	defer f.Close()
}
