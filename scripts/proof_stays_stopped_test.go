package update

import "testing"

// Does with the service what an update that is undone does: it looks whether the service is
// stopped on purpose, stops it, and starts it again unless it was.
func TestProofAsk(t *testing.T) {
	c := newServiceController("Trellis")
	u := &Updater{Method: windowsMethod{name: "Trellis", service: c}}
	t.Logf("PROOF an automatic run: %v", u.checkStopped(t.Context()))
	down, err := u.downOnPurpose(t.Context())
	t.Logf("PROOF stopped on purpose: %t, %v", down, err)
	if err != nil {
		t.Fatal(err)
	}
	if err = c.Stop(t.Context()); err != nil {
		t.Fatal(err)
	}
	if !down {
		if err = c.Start(t.Context()); err != nil {
			t.Fatal(err)
		}
	}
}
