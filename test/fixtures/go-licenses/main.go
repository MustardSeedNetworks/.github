// Package main imports one dependency whose LICENSE is the short Apache-2.0
// notice rather than the full text, the form go-licenses v2.0.1 cannot
// classify (.github#404). ci.yml's reusable-tools job runs the pinned
// go-licenses against it.
package main

import (
	"fmt"

	"github.com/cyberphone/json-canonicalization/go/src/webpki.org/jsoncanonicalizer"
)

func main() {
	out, err := jsoncanonicalizer.Transform([]byte(`{"b":1,"a":2}`))
	fmt.Println(string(out), err)
}
