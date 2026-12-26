// The product's updater without its download: the packages come from a folder, and it
// does what an automatic run does. For the proof only.
package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime/pprof"
	"time"

	"github.com/MustardSeedNetworks/roots/pkg/release"
	"github.com/MustardSeedNetworks/roots/pkg/update"
)

// product is Trellis's updatepolicy.Product. That does not build with this roots yet.
var product = update.Product{
	Name: "trellisd", Repository: "MustardSeedNetworks/trellis", LaunchdLabel: "net.mustardseed.trellis",
	DarwinBinary: "/Applications/Trellis.app/Contents/MacOS/trellisd", WindowsService: "Trellis", WindowsTask: "Trellis Update",
	KeepOnRollback: []string{"auth", "setup", "recovery", "capture-adapters", "capture-adapter-selected"},
	WindowsPackage: update.WindowsPackage{UpgradeCode: "6B0C1C5E-3D0F-4B7A-9E52-7C1F0A84D2B6", InstallDir: "Trellis"},
}

type folder struct{ dir, latest string }

func (f folder) Latest(context.Context) (string, error) { return "v" + f.latest, nil }
func (folder) Open(context.Context, string, string) (io.ReadCloser, error) {
	return nil, errors.New("not used")
}
func (f folder) Fetch(_ context.Context, _ release.Source, _, asset, dir string) (string, error) {
	data, err := os.ReadFile(filepath.Join(f.dir, asset))
	if err != nil {
		return "", err
	}
	path := filepath.Join(dir, asset)
	return path, os.WriteFile(path, data, 0o600)
}
func (folder) Verify(string, string, string) error { return nil }

func main() {
	// Says where it stands if it does not end.
	time.AfterFunc(10*time.Minute, func() {
		fmt.Println("HANGS")
		_ = pprof.Lookup("goroutine").WriteTo(os.Stdout, 2)
		list, _ := exec.Command("powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object Name -match 'msiexec|trellis|helper|cmd|powershell|updater|sc.exe' | ForEach-Object { \"$($_.ProcessId) $($_.ParentProcessId) $($_.CreationDate) $($_.CommandLine)\" }; (Get-Service Trellis,msiserver -ErrorAction SilentlyContinue | Out-String)").CombinedOutput()
		fmt.Println(string(list))
		os.Exit(3)
	})
	dir, running, latest := os.Args[1], os.Args[2], os.Args[3]
	exe := filepath.Join(os.Getenv("ProgramFiles"), "Trellis", "trellisd.exe")
	data := filepath.Join(os.Getenv("ProgramData"), "Trellis", "data")
	method, err := update.Detect(context.Background(), update.ExecRunner, product, "windows", exe, running)
	if err != nil {
		fmt.Println("DETECT", err)
		os.Exit(2)
	}
	from := folder{dir, latest}
	u := &update.Updater{Product: product, Verifier: from, Source: from, Method: method, DataDir: data,
		LockDir: data, Running: running, GOARCH: "amd64", Health: update.ServiceHealth(data, func() (string, error) { return "", errors.New("the release does not name its certificate") })}
	installed, err := u.Run(context.Background())
	st := update.StatusFor(time.Now(), running, installed, err)
	fmt.Printf("OUTCOME %s cause=%q from=%s to=%s\nERROR %s\n", st.Outcome, st.Cause, st.From, st.To, st.Error)
	if err = update.SaveStatus(data, st); err != nil {
		fmt.Println("STATUS NOT SAVED", err)
	}
}
