//go:build windows

// Command startprobe is a service that starts the way its mode file says, to
// measure how long Windows Installer waits for it.
package main

import (
	"fmt"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"time"

	"golang.org/x/sys/windows/svc"
	"golang.org/x/sys/windows/svc/eventlog"
	"golang.org/x/sys/windows/svc/mgr"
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

// serving is there while the service serves, for the wait verb.
const serving = dir + "serving"

// beat changes while a start gets on, as the instance lock's does.
const beat = dir + "beat"

// How long a start may be silent. One that is pending fails after that, as it does
// today; one that runs counts as installed, as it does today.
const (
	silentRunning = 60 * time.Second
	silentPending = 5 * time.Minute
)

// follow is the wait verb: it ends when the service serves or has stopped, and
// goes on while it says that it gets on. With now it judges what is there.
func follow(now bool) int {
	s, done, err := open()
	if err != nil {
		fmt.Println("cannot tell:", err)
		return 0
	}
	defer done()
	sign, last := time.Now(), time.Time{}
	for {
		st, err := s.Query()
		if err != nil {
			fmt.Println("cannot tell:", err)
			return 0
		}
		if info, statErr := os.Stat(beat); statErr == nil && info.ModTime() != last {
			sign, last = time.Now(), info.ModTime()
		}
		_, missing := os.Stat(serving)
		silent := time.Since(sign)
		switch {
		case st.State == svc.Stopped:
			fmt.Println(reason())
			return 1
		case st.State == svc.Running && (now || missing == nil):
			fmt.Println("it runs, and serves:", missing == nil)
			return 0
		case st.State == svc.Running && silent > silentRunning:
			fmt.Println("it runs, and does not say whether it serves")
			return 0
		case st.State != svc.Running && (now || silent > silentPending):
			fmt.Println("it does not come to run")
			return 1
		}
		time.Sleep(200 * time.Millisecond)
	}
}

// reason is the service's newest entry in the Application event log.
func reason() string {
	out, err := exec.Command(os.Getenv("SystemRoot")+`\System32\wevtutil.exe`, "qe", "Application",
		"/q:*[System[Provider[@Name='"+name+"']]]", "/c:1", "/rd:true", "/f:text").CombinedOutput()
	if err != nil {
		return "it has stopped; the event log cannot be read: " + err.Error()
	}
	return string(out)
}

// lines writes lines of several lengths, each with its length at both ends, to
// see which of them reach the installer's log.
func lines() {
	line := func(tag string, n int) string {
		tag = fmt.Sprintf("[%s %d]", tag, n)
		return tag + strings.Repeat("x", max(0, n-2*len(tag))) + tag + "\n"
	}
	for _, n := range []int{100, 300, 500, 900, 1000, 1020, 1030, 1100, 2000, 100} {
		fmt.Print(line("alone", n))
		time.Sleep(300 * time.Millisecond)
	}
	for i := range 20 {
		fmt.Print(line(fmt.Sprintf("quick-%d", i), 200))
	}
	time.Sleep(300 * time.Millisecond)
	var all string
	for i := range 20 {
		all += line(fmt.Sprintf("together-%d", i), 200)
	}
	fmt.Print(all)
	time.Sleep(300 * time.Millisecond)
	fmt.Print(line("umlaut \u00c4", 100))
	fmt.Print(line("last", 100))
}

// explain writes the state and the reason, each in one line.
func explain() {
	if kind, _ := mode(); kind == "lines" {
		lines()
		return
	}
	s, done, err := open()
	if err != nil {
		fmt.Println("StartProbe: its state is not known:", err)
		return
	}
	defer done()
	st, err := s.Query()
	fmt.Printf("StartProbe: the service is in state %d, process %d, exit code %d %v\n", st.State, st.ProcessId, st.ServiceSpecificExitCode, err)
	fmt.Println("StartProbe: event log: " + strings.Join(strings.Fields(reason()), " ") + " | " + strings.Repeat("0123456789", 60) + " THE END")
}

// stopped waits for the service to stop, which the installer only asked for.
func stopped() {
	s, done, err := open()
	if err != nil {
		return
	}
	defer done()
	for end := time.Now().Add(time.Minute); time.Now().Before(end); time.Sleep(200 * time.Millisecond) {
		if st, err := s.Query(); err != nil || st.State == svc.Stopped {
			return
		}
	}
}

func open() (*mgr.Service, func(), error) {
	m, err := mgr.Connect()
	if err != nil {
		return nil, nil, err
	}
	s, err := m.OpenService(name)
	if err != nil {
		_ = m.Disconnect()
		return nil, nil, err
	}
	return s, func() { _ = s.Close(); _ = m.Disconnect() }, nil
}

func report(text string) {
	_ = eventlog.InstallAsEventCreate(name, eventlog.Error)
	if log, err := eventlog.Open(name); err == nil {
		_ = log.Error(1, text)
		_ = log.Close()
	}
}

type service struct{}

func (service) Execute(_ []string, requests <-chan svc.ChangeRequest, status chan<- svc.Status) (bool, uint32) {
	kind, wait := mode()
	_, _ = os.Remove(serving), os.Remove(beat)
	note("start, mode %s %s", kind, wait)
	status <- svc.Status{State: svc.StartPending}
	switch kind {
	case "refuse":
		note("refused, code 1")
		report("StartProbe refused to start: the reason that this very start wrote")
		return true, 1
	case "refuse0": // as roots' operator stop: stopped, no failure
		note("refused, code 0")
		return false, 0
	case "hangs":
		select {}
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
		if wait > 0 {
			break
		}
		fallthrough
	case "quiet", "pending", "slowstop", "lines":
		_ = os.WriteFile(serving, nil, 0o600)
	case "ends", "ends0": // it finds only now that it cannot run
		over = time.After(wait)
	}
	tick := time.NewTicker(2 * time.Second)
	defer tick.Stop()
	for n := 0; ; {
		select {
		case <-tick.C:
			if kind == "beats" && ready == nil {
				ready = time.After(wait)
			}
			if kind == "beats" {
				n++
				_ = os.WriteFile(beat, []byte(strconv.Itoa(n)), 0o600)
			}
		case <-over:
			note("ended by itself")
			if kind == "ends0" {
				return false, 0
			}
			return true, 1
		case <-ready:
			_ = os.WriteFile(serving, nil, 0o600)
			note("ready")
		case req := <-requests:
			switch req.Cmd {
			case svc.Interrogate:
				status <- req.CurrentStatus
			case svc.Stop, svc.Shutdown:
				if kind == "slowstop" {
					status <- svc.Status{State: svc.StopPending, WaitHint: 30000}
					time.Sleep(wait)
				}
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
	if len(os.Args) > 1 && os.Args[1] == "explain" {
		explain()
		return
	}
	if len(os.Args) > 1 && os.Args[1] == "stopped" {
		stopped()
		note("the stop was waited for")
		return
	}
	if len(os.Args) > 1 && os.Args[1] == "wait" {
		code := follow(len(os.Args) > 2)
		note("wait ended with %d", code)
		os.Exit(code)
	}
	if err := svc.Run(name, service{}); err != nil {
		note("svc.Run: %v", err)
		os.Exit(1)
	}
}
