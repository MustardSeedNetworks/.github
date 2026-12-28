//go:build windows

// widget is a small product with the real updater in it, installed from the fleet's real
// package. proof/cuts.ps1 ends it after a given change to the updater's records.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/MustardSeedNetworks/roots/pkg/atomicfile"
	"github.com/MustardSeedNetworks/roots/pkg/buildinfo"
	"github.com/MustardSeedNetworks/roots/pkg/httpserver"
	"github.com/MustardSeedNetworks/roots/pkg/instance"
	"github.com/MustardSeedNetworks/roots/pkg/release"
	"github.com/MustardSeedNetworks/roots/pkg/update"
	"github.com/MustardSeedNetworks/roots/pkg/winservice"
)

// Set by the linker.
var (
	version = "0.0.0"
	broken  = ""
)

const (
	place   = `C:\cutproof`
	dataDir = `C:\ProgramData\Widget`
	addr    = "127.0.0.1:9123"
)

func main() {
	args := strings.Join(os.Args[1:], " ")
	log, err := os.OpenFile(filepath.Join(place, "widget.log"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err == nil {
		slog.SetDefault(slog.New(slog.NewTextHandler(io.MultiWriter(os.Stderr, log), nil)).With("version", version, "args", args, "pid", os.Getpid()))
	}
	switch args {
	case "service run":
		err = winservice.Service{Name: "Widget", Args: []string{"service", "run"}}.Run(func() (func(context.Context) error, error) { return prepare() })
	case "update --scheduled":
		err = verb(update.Args{Scheduled: true})
	case "update --settle":
		err = verb(update.Args{Settle: true})
	case "ask install":
		err = ask(update.ActionInstall, "")
	case "ask rollback":
		var point update.RollbackPoint
		var found bool
		if point, found, err = update.LoadRollbackPoint(dataDir, version); err == nil && !found {
			err = errors.New("there is no rollback point")
		}
		if err == nil {
			err = ask(update.ActionRollback, point.Version)
		}
	case "version --json":
		err = json.NewEncoder(os.Stdout).Encode(info())
	case "--version":
		fmt.Println("widget " + version)
	default: // setup and install-ca, which the package calls
	}
	if err != nil {
		slog.Error("ended", "error", err)
		os.Exit(1)
	}
}

func ask(action update.Action, target string) error {
	return errors.Join(update.SaveSettings(dataDir, update.Settings{Mode: update.ModeCheck}),
		update.SaveRequest(dataDir, update.Request{
			Action: action, Trigger: update.TriggerRequest, RequestedAt: time.Now(), By: "proof", Version: target,
		}))
}

func info() buildinfo.Info {
	return buildinfo.Info{Product: "widget", Version: version, UIBuildHash: "none"}
}

func schema() int {
	major, _, _ := strings.Cut(version, ".")
	n, _ := strconv.Atoi(major)
	return n
}

// prepare raises an older schema and refuses a newer one in any of the parts, so that data of
// two versions is seen.
func prepare() (func(context.Context) error, error) {
	lock, err := instance.Acquire(dataDir)
	if err != nil {
		return nil, err
	}
	if err = update.CheckState(product(), dataDir); err != nil {
		return nil, err
	}
	for n := range 40 {
		name := filepath.Join(dataDir, fmt.Sprintf("part%02d", n))
		data, readErr := os.ReadFile(name)
		if readErr != nil && !errors.Is(readErr, os.ErrNotExist) {
			return nil, readErr
		}
		if have, _ := strconv.Atoi(string(data)); have > schema() {
			return nil, fmt.Errorf("%s has schema %d and this release reads %d", name, have, schema())
		}
		if err = atomicfile.WriteFile(name, []byte(strconv.Itoa(schema())), 0o600); err != nil {
			return nil, err
		}
	}
	ln, err := httpserver.Listen(context.Background(), httpserver.Config{
		Addr: addr, Explicit: true, CertDir: filepath.Join(dataDir, "certs"), BeforeServing: product().Answering(dataDir),
	})
	if err != nil {
		return nil, err
	}
	bound, ok := ln.Addr().(*net.TCPAddr)
	if !ok {
		return nil, errors.New("no address")
	}
	if err = lock.Publish(bound.AddrPort(), ln.Fingerprint()); err != nil {
		return nil, err
	}
	mux := http.NewServeMux()
	mux.HandleFunc(buildinfo.Path, func(w http.ResponseWriter, _ *http.Request) {
		if broken != "" {
			http.Error(w, "not healthy", http.StatusServiceUnavailable)
			return
		}
		_ = json.NewEncoder(w).Encode(info())
	})
	serving, err := httpserver.Start(&http.Server{Handler: mux, ReadHeaderTimeout: time.Second}, ln)
	if err != nil {
		return nil, err
	}
	return func(ctx context.Context) error {
		defer func() { _ = lock.Release() }()
		select {
		case err := <-serving.Err():
			return err
		case <-ctx.Done():
			return nil
		}
	}, nil
}

func product() update.Product {
	return update.Product{
		Name: "widget", Repository: "example/widget", LaunchdLabel: "com.widget", DarwinBinary: "/usr/local/widget/widget",
		WindowsService: "Widget", WindowsTask: "Widget Update",
		WindowsPackage: update.WindowsPackage{UpgradeCode: "5E0A8C51-7F6B-4C0E-9D34-2B1C7A90E6F2", InstallDir: "Widget"},
	}
}

func verb(args update.Args) error {
	return update.CLI{
		Product: product(), Running: version, DataDir: dataDir, LockDir: dataDir, Out: os.Stdout, Log: slog.Default(),
		SetupComplete: func() (bool, error) { return true, nil },
		DaemonHealth: update.ServiceHealth(dataDir, func() (string, error) {
			return "", errors.New("the service does not say which certificate it serves")
		}),
		Extend: func(_ context.Context, u *update.Updater) func() error {
			u.Verifier, u.Source, u.HealthTimeout, u.AfterStep = local{}, local{}, 20*time.Second, cutter()
			return func() error { return nil }
		},
	}.Run(context.Background(), args)
}

// cutter ends everything after as many changes as the first number in cut-at says, and takes
// that number out, so that the next run is cut off at the second.
func cutter() func() {
	file := filepath.Join(place, "cut-at")
	raw, err := os.ReadFile(file)
	if err != nil {
		return nil
	}
	first, rest, _ := strings.Cut(strings.TrimSpace(string(raw)), " ")
	left, err := strconv.Atoi(first)
	if err != nil {
		return nil
	}
	before := records()
	return func() {
		now := records()
		if now == before {
			return
		}
		what := changed(before, now)
		if before, left = now, left-1; left > 0 {
			return
		}
		slog.Info("CUT", "after", what)
		if err := errors.Join(os.WriteFile(file, []byte(rest), 0o600), os.WriteFile(filepath.Join(place, "was-cut"), []byte(what), 0o600)); err != nil {
			panic(err)
		}
		// The service and an installer's processes too, and this one last.
		for _, name := range []string{"msiexec.exe", "msihelper.exe"} {
			_ = exec.Command("taskkill", "/F", "/IM", name).Run()
		}
		_ = exec.Command("taskkill", "/F", "/IM", "widget.exe").Run()
		os.Exit(9)
	}
}

func changed(before, now string) string {
	had := map[string]bool{}
	for line := range strings.Lines(before) {
		had[line] = true
	}
	var names []string
	for line := range strings.Lines(now) {
		if !had[line] {
			names = append(names, strings.TrimPrefix(strings.Split(line, "|")[0], `C:\ProgramData\`))
		}
		delete(had, line)
	}
	for line := range had {
		names = append(names, "gone or older: "+strings.TrimPrefix(strings.Split(line, "|")[0], `C:\ProgramData\`))
	}
	return strings.Join(names, ", ")
}

// records tells one state of the updater's own files from another.
func records() string {
	var all strings.Builder
	for _, pattern := range []string{
		dataDir + `\update-*`, `C:\ProgramData\.widget-*\*`, `C:\ProgramData\.widget-*\*\*.json`, `C:\Program Files\Widget\*`,
	} {
		names, _ := filepath.Glob(pattern)
		for _, name := range names {
			if info, err := os.Lstat(name); err == nil {
				fmt.Fprintf(&all, "%s|%d|%d\n", name, info.Size(), info.ModTime().UnixNano())
			}
		}
	}
	return all.String()
}

// local serves the releases that the job built. Signatures are pkg/release's to test.
type local struct{}

func (local) Latest(context.Context) (string, error) {
	latest, err := os.ReadFile(filepath.Join(place, "latest"))
	return strings.TrimSpace(string(latest)), err
}

func (local) Open(context.Context, string, string) (io.ReadCloser, error) {
	return nil, errors.New("not used")
}

func (local) Fetch(_ context.Context, _ release.Source, _, asset, dir string) (string, error) {
	slog.Info("download", "asset", asset)
	if _, err := os.Lstat(filepath.Join(place, "hang")); err == nil {
		time.Sleep(time.Hour)
	}
	data, err := os.ReadFile(filepath.Join(place, asset))
	if err != nil {
		return "", err
	}
	path := filepath.Join(dir, asset)
	return path, atomicfile.WriteFile(path, data, 0o600)
}

func (local) Verify(_, dir, asset string) error {
	_, err := os.Stat(filepath.Join(dir, asset))
	return err
}
