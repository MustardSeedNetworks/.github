// The product's updater without its download: the packages come from a folder, and it
// does what an automatic run does. For the proof only.
package main

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"time"

	"github.com/MustardSeedNetworks/roots/pkg/release"
	"github.com/MustardSeedNetworks/roots/pkg/update"
	"github.com/MustardSeedNetworks/trellis/internal/updatepolicy"
)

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

func health(ctx context.Context, want string) error {
	client := &http.Client{Timeout: 3 * time.Second, Transport: &http.Transport{TLSClientConfig: &tls.Config{InsecureSkipVerify: true}}}
	last := errors.New("never asked")
	for ctx.Err() == nil {
		if res, err := client.Get("https://localhost:8446/__version"); err != nil {
			last = err
		} else {
			var v struct{ Version string }
			err = json.NewDecoder(res.Body).Decode(&v)
			_ = res.Body.Close()
			if err == nil && (v.Version == want || v.Version == "v"+want) {
				return nil
			}
			last = fmt.Errorf("it is %q (%w)", v.Version, errors.Join(err))
		}
		time.Sleep(time.Second)
	}
	return fmt.Errorf("not healthy: %w", last)
}

func main() {
	dir, running, latest := os.Args[1], os.Args[2], os.Args[3]
	exe := filepath.Join(os.Getenv("ProgramFiles"), "Trellis", "trellisd.exe")
	data := filepath.Join(os.Getenv("ProgramData"), "Trellis", "data")
	method, err := update.Detect(context.Background(), update.ExecRunner, updatepolicy.Product(), "windows", exe, running)
	if err != nil {
		fmt.Println("DETECT", err)
		os.Exit(2)
	}
	from := folder{dir, latest}
	u := &update.Updater{Product: updatepolicy.Product(), Verifier: from, Source: from, Method: method, DataDir: data,
		LockDir: data, Running: running, GOARCH: "amd64", Health: health}
	installed, err := u.Run(context.Background())
	st := update.StatusFor(time.Now(), running, installed, err)
	fmt.Printf("OUTCOME %s cause=%q from=%s to=%s\nERROR %s\n", st.Outcome, st.Cause, st.From, st.To, st.Error)
	if err = update.SaveStatus(data, st); err != nil {
		fmt.Println("STATUS NOT SAVED", err)
	}
}
