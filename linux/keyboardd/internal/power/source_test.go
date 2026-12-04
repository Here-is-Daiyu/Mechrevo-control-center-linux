package power

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestObserverIgnoresInitialUnknownAndDuplicateSamples(t *testing.T) {
	o := &observer{}
	edges := 0
	changed := func() { edges++ }
	o.sample(false, errors.New("missing"), changed)
	o.sample(true, nil, changed)
	o.sample(true, nil, changed)
	o.sample(false, errors.New("transient read failure"), changed)
	o.sample(false, nil, changed)
	o.sample(false, nil, changed)
	o.sample(true, nil, changed)
	if edges != 2 {
		t.Fatalf("edge count = %d", edges)
	}
}

func TestReadOnlineCombinesAdaptersAndIgnoresBattery(t *testing.T) {
	root := t.TempDir()
	write := func(name, kind, online string) {
		t.Helper()
		p := filepath.Join(root, name)
		if err := os.MkdirAll(p, 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(p, "type"), []byte(kind), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(p, "online"), []byte(online), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	write("BAT0", "Battery", "garbage")
	write("AC0", "Mains", "0\n")
	write("USBC", "USB", "1\n")
	if online, err := ReadOnline(root); err != nil || !online {
		t.Fatalf("online/error=%v/%v", online, err)
	}
	write("USBC", "USB", "0")
	if online, err := ReadOnline(root); err != nil || online {
		t.Fatalf("offline/error=%v/%v", online, err)
	}
	write("USBC", "USB", "unknown")
	if _, err := ReadOnline(root); err == nil {
		t.Fatal("invalid online became a power edge")
	}
	if _, err := ReadOnline(t.TempDir()); err == nil {
		t.Fatal("missing supply became offline")
	}
}

func TestMonitorStopsBeforeControllerShutdown(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	done := start(ctx, func() (bool, error) { return true, nil }, func() { t.Error("unexpected transition") })
	cancel()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("monitor failed to stop")
	}
}
