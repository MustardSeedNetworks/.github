//go:build windows

// Command startprobe is a service that starts the way its mode file says, to
// measure how long Windows Installer waits for it.
package main

import (
	"fmt"
	"os"
	"strconv"
	"strings"
	"time"

	"golang.org/x/sys/windows/svc"
)

const (
	dir  = `C:\probe\`
	name = "StartProbe"
)

var version = "1"

func note(format string, args ...any) {
	f, err := os.OpenFile(dir+"probe.log", os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		return
	}
	defer f.Close()
	fmt.Fprintf(f, "%s v%s pid %d "+format+"\n",
		append([]any{time.Now().UTC().Format("15:04:05.000"), version, os.Getpid()}, args...)...)
}

// mode is <kind>:<seconds>, one file for each version of the program.
func mode() (string, time.Duration) {
	text, err := os.ReadFile(dir + "mode-" + version + ".txt")
	if err != nil {
		return "ready", 0
	}
	kind, seconds, _ := strings.Cut(strings.TrimSpace(string(text)), ":")
	n, _ := strconv.Atoi(seconds)
	return kind, time.Duration(n) * time.Second
}

type service struct{}

func (service) Execute(_ []string, requests <-chan svc.ChangeRequest, status chan<- svc.Status) (bool, uint32) {
	kind, wait := mode()
	note("start, mode %s %s", kind, wait)
	status <- svc.Status{State: svc.StartPending}
	switch kind {
	case "refuse":
		note("refused, code 1")
		return true, 1
	case "refuse0": // as roots' operator stop: stopped, no failure
		note("refused, code 0")
		return false, 0
	case "quiet": // as roots winservice: pending once, no hint, no checkpoint
		time.Sleep(wait)
	case "pending": // pending, with a checkpoint that grows
		for begun, n := time.Now(), uint32(1); time.Since(begun) < wait; n++ {
			status <- svc.Status{State: svc.StartPending, CheckPoint: n, WaitHint: 10000}
			time.Sleep(2 * time.Second)
		}
	}
	status <- svc.Status{State: svc.Running, Accepts: svc.AcceptStop | svc.AcceptShutdown}
	note("running")
	var ready, over <-chan time.Time
	switch kind {
	case "ready":
		ready = time.After(wait)
	case "ends", "ends0": // it finds only now that it cannot run
		over = time.After(wait)
	}
	for {
		select {
		case <-over:
			note("ended by itself")
			if kind == "ends0" {
				return false, 0
			}
			return true, 1
		case <-ready:
			note("ready")
		case req := <-requests:
			switch req.Cmd {
			case svc.Interrogate:
				status <- req.CurrentStatus
			case svc.Stop, svc.Shutdown:
				note("stopped")
				return false, 0
			}
		}
	}
}

func main() {
	if len(os.Args) > 1 && os.Args[1] == "check" {
		if kind, _ := mode(); kind == "refuse" {
			note("check: would refuse")
			os.Exit(3)
		}
		note("check: fine")
		return
	}
	if err := svc.Run(name, service{}); err != nil {
		note("svc.Run: %v", err)
		os.Exit(1)
	}
}
