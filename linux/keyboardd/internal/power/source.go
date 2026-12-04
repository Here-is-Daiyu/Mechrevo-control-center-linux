// Package power observes AC edges without opening HID or capturing input.
package power

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"
)

func ReadOnline(root string) (bool, error) {
	entries, err := os.ReadDir(root)
	if err != nil {
		return false, err
	}
	found, online := false, false
	for _, entry := range entries {
		directory := filepath.Join(root, entry.Name())
		kind, err := os.ReadFile(filepath.Join(directory, "type"))
		if err != nil {
			return false, err
		}
		switch strings.TrimSpace(string(kind)) {
		case "Mains", "USB", "USB_C", "USB_PD", "USB_PD_DRP", "Wireless":
		default:
			continue
		}
		value, err := os.ReadFile(filepath.Join(directory, "online"))
		if err != nil {
			return false, err
		}
		switch strings.TrimSpace(string(value)) {
		case "1":
			online = true
		case "0":
		default:
			return false, fmt.Errorf("invalid power source online value")
		}
		found = true
	}
	if !found {
		return false, fmt.Errorf("no external power source found")
	}
	return online, nil
}

type observer struct {
	known  bool
	online bool
}

func (o *observer) sample(online bool, err error, changed func()) {
	if err != nil {
		return // Unknown is not a power-off edge; retain the last known baseline.
	}
	if o.known && o.online != online {
		changed()
	}
	o.known, o.online = true, online
}

// Start seeds synchronously so a transition immediately after startup is not
// lost. Notifications only arm recovery; they never turn on the keyboard.
func Start(ctx context.Context, changed func()) <-chan struct{} {
	read := func() (bool, error) { return ReadOnline("/sys/class/power_supply") }
	return start(ctx, read, changed)
}

func start(ctx context.Context, read func() (bool, error), changed func()) <-chan struct{} {
	done := make(chan struct{})
	o := &observer{}
	online, err := read()
	o.sample(online, err, changed)
	go func() {
		defer close(done)
		ticker := time.NewTicker(time.Second)
		defer ticker.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
				online, err := read()
				o.sample(online, err, changed)
			}
		}
	}()
	return done
}
