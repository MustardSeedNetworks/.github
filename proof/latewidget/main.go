//go:build unix

// widget has the real updater in it, and is started by the units and jobs of a real product.
// Its download only says that it was reached: it hangs while the file hang is there, and
// fails otherwise. proof/late.sh ends it there and imitates the next start of the computer.
package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/MustardSeedNetworks/roots/pkg/release"
	"github.com/MustardSeedNetworks/roots/pkg/update"
)

// Set by the linker.
var place = ""

func main() {
	dataDir := filepath.Join(place, "data")
	product := update.Product{
		Name: "widget", Repository: "example/widget", LaunchdLabel: "com.widget", DarwinBinary: "/usr/local/widget/widget",
	}
	cli := update.CLI{
		Product: product, Running: "1.0.0", DataDir: dataDir, LockDir: dataDir, Out: os.Stdout, Log: slog.Default(),
		SetupComplete: func() (bool, error) { return true, nil },
		DaemonHealth:  func(context.Context, string) error { return nil },
		Extend: func(_ context.Context, u *update.Updater) func() error {
			u.Verifier, u.Source = local{}, local{}
			return func() error { return nil }
		},
	}
	if strings.HasPrefix(strings.Join(os.Args[1:], " "), "update --scheduled") {
		note("start")
		defer note("end")
	}
	var err error
	switch args := strings.Join(os.Args[1:], " "); args {
	case "serve":
		time.Sleep(24 * time.Hour)
	case "ask":
		err = errors.Join(update.SaveSettings(dataDir, update.Settings{Mode: update.ModeCheck}),
			update.SaveRequest(dataDir, update.Request{
				Action: update.ActionInstall, Trigger: update.TriggerRequest, RequestedAt: time.Now().UTC(), By: "proof",
			}))
	case "update --scheduled":
		err = cli.Run(context.Background(), update.Args{Scheduled: true})
	case "update --settle":
		err = cli.Run(context.Background(), update.Args{Settle: true})
	case "--version":
		fmt.Println("widget 1.0.0")
	case "version --json":
		fmt.Println(`{"product":"widget","version":"1.0.0"}`)
	default:
		err = fmt.Errorf("unknown: %q", args)
	}
	if err != nil {
		slog.Error("ended", "error", err)
		os.Exit(1)
	}
}

// note adds a line that says when this process did what.
func note(what string) {
	if f, err := os.OpenFile(filepath.Join(place, "times"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600); err == nil {
		_, _ = fmt.Fprintf(f, "%.3f updater %d %s\n", float64(time.Now().UnixMicro())/1e6, os.Getpid(), what)
		_ = f.Close()
	}
}

type local struct{}

func (local) Latest(context.Context) (string, error) { return "v2.0.0", nil }

func (local) Open(context.Context, string, string) (io.ReadCloser, error) {
	return nil, errors.New("not used")
}

func (local) Fetch(context.Context, release.Source, string, string, string) (string, error) {
	f, err := os.OpenFile(filepath.Join(place, "downloads"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		return "", err
	}
	_, err = fmt.Fprintln(f, time.Now().UTC().Format(time.RFC3339), os.Getpid())
	if err = errors.Join(err, f.Close()); err != nil {
		return "", err
	}
	note("download")
	if _, err = os.Lstat(filepath.Join(place, "hang")); err == nil {
		time.Sleep(time.Hour)
	}
	return "", errors.New("the proof has no release to download")
}

func (local) Verify(string, string, string) error { return errors.New("not used") }
