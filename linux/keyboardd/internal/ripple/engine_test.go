package ripple

import (
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/mechrevo/control-center/keyboardd/internal/keymap"
	"github.com/mechrevo/control-center/keyboardd/usb"
)

type fakeHardware struct {
	effect usb.Effect
}

func (f *fakeHardware) IsConnected() bool { return true }

func (f *fakeHardware) GetEffect() (usb.Effect, error) { return f.effect, nil }

func (f *fakeHardware) EnableUserMode(brightness byte) error {
	f.effect = usb.Effect{0x33, 0, brightness, 0, 0, 0}
	return nil
}

func (f *fakeHardware) CommitFrame(usb.Frame, usb.CommitOptions) error {
	return nil
}

func newTestEngine(t *testing.T) *Engine {
	t.Helper()
	engine, err := New(
		&fakeHardware{},
		&keymap.Layout{ByName: map[string]keymap.KeyInfo{
			"A": {LED: [2]int{0, 0}, Phys: [4]float64{0, 0, 10, 10}},
		}},
		DefaultConfig(),
	)
	if err != nil {
		t.Fatal(err)
	}
	return engine
}

func TestFrameIntervalPreservesLegacyReactiveBounds(t *testing.T) {
	for _, test := range []struct {
		speed float64
		want  time.Duration
	}{
		{speed: 0.01, want: 50 * time.Millisecond},
		{speed: 1.0 / 30.0, want: 50 * time.Millisecond},
		{speed: 0.06, want: 60 * time.Millisecond},
		{speed: 0.20, want: 80 * time.Millisecond},
	} {
		if actual := frameInterval(Config{Speed: test.speed}); actual != test.want {
			t.Errorf("frameInterval(%v) = %s, want %s", test.speed, actual, test.want)
		}
		engine, err := New(
			&fakeHardware{},
			&keymap.Layout{ByName: map[string]keymap.KeyInfo{
				"A": {LED: [2]int{0, 0}, Phys: [4]float64{0, 0, 10, 10}},
			}},
			Config{Speed: test.speed},
		)
		if err != nil {
			t.Fatal(err)
		}
		if reported := engine.Config().Speed; reported != test.want.Seconds() {
			t.Errorf("reported interval for %v = %v seconds, want %v", test.speed, reported, test.want.Seconds())
		}
	}
}

func TestPalettePreservesLegacyDefaultAndExplicitColors(t *testing.T) {
	primary := [3]byte{56, 189, 248}
	defaults := palette(Config{Color: primary})
	if len(defaults) != 9 || defaults[0] != primary || defaults[8] != [3]byte{255, 255, 255} {
		t.Fatalf("default palette = %v", defaults)
	}
	explicit := [][3]byte{{1, 2, 3}, {}, {4, 5, 6}}
	actual := palette(Config{Color: primary, Colors: explicit})
	if len(actual) != 2 || actual[0] != explicit[0] || actual[1] != explicit[2] {
		t.Fatalf("explicit palette = %v", actual)
	}
}

func TestConcurrentStartCreatesExactlyOneRenderLoop(t *testing.T) {
	engine := newTestEngine(t)
	const callers = 16
	ready := make(chan struct{})
	var successful atomic.Int32
	var wait sync.WaitGroup
	wait.Add(callers)
	for index := 0; index < callers; index++ {
		go func() {
			defer wait.Done()
			<-ready
			if err := engine.Start(); err == nil {
				successful.Add(1)
			} else if !strings.Contains(err.Error(), "already attempted") {
				t.Errorf("unexpected concurrent start error: %v", err)
			}
		}()
	}
	close(ready)
	wait.Wait()
	if successful.Load() != 1 {
		t.Fatalf("successful starts = %d, want 1", successful.Load())
	}
	engine.Stop()
}

func TestConcurrentStopIsIdempotent(t *testing.T) {
	engine := newTestEngine(t)
	if err := engine.Start(); err != nil {
		t.Fatal(err)
	}
	const callers = 16
	ready := make(chan struct{})
	var wait sync.WaitGroup
	wait.Add(callers)
	for index := 0; index < callers; index++ {
		go func() {
			defer wait.Done()
			<-ready
			engine.Stop()
		}()
	}
	close(ready)
	wait.Wait()
}

func TestStopBeforeStartReturnsAndRejectsLateStart(t *testing.T) {
	engine := newTestEngine(t)
	done := make(chan struct{})
	go func() {
		engine.Stop()
		close(done)
	}()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("stop before start did not return")
	}
	if err := engine.Start(); err == nil || !strings.Contains(err.Error(), "stopped") {
		t.Fatalf("late start error = %v, want stopped", err)
	}
}

func TestDiamondPulseStartsAtCenterAndReachesEqualManhattanDistancesTogether(t *testing.T) {
	engine, err := New(&fakeHardware{}, &keymap.Layout{ByName: map[string]keymap.KeyInfo{
		"ROTATE":   {LED: [2]int{0, 0}, Phys: [4]float64{0, 0, 10, 10}},
		"Center":   {LED: [2]int{0, 1}, Phys: [4]float64{20, 20, 10, 10}},
		"Axis":     {LED: [2]int{0, 2}, Phys: [4]float64{40, 20, 10, 10}},
		"Diagonal": {LED: [2]int{0, 3}, Phys: [4]float64{30, 30, 10, 10}},
		"Corner":   {LED: [2]int{0, 4}, Phys: [4]float64{40, 40, 10, 10}},
	}}, DefaultConfig())
	if err != nil {
		t.Fatal(err)
	}
	engine.ModePulse([3]byte{255, 40, 65}, "diamond")
	start, _ := engine.render(engine.pulseStart)
	mid, _ := engine.render(engine.pulseStart.Add(490 * time.Millisecond))
	valley, _ := engine.render(engine.pulseStart.Add(130 * time.Millisecond))
	echo, _ := engine.render(engine.pulseStart.Add(260 * time.Millisecond))
	if echo[0][1][0] <= valley[0][1][0] || echo[0][1][0] >= start[0][1][0] {
		t.Fatalf("expected a distinct second center pulse: %v -> %v -> %v", start[0], valley[0], echo[0])
	}
	if start[0][1][0] <= start[0][0][0] || mid[0][2] != mid[0][3] || mid[0][2][0] <= mid[0][1][0] {
		t.Fatalf("unexpected diamond progression: %v -> %v", start[0], mid[0])
	}
}

func TestModePulseColorExpansionExpiryAndCancel(t *testing.T) {
	engine := newTestEngine(t)
	engine.CancelModePulse()
	if len(engine.pulses) != 0 {
		t.Fatal("cancelling an absent overlay scheduled an unsolicited HID frame")
	}
	engine.ModePulse([3]byte{40, 140, 255}, "diamond")
	start := engine.pulseStart
	frame, active := engine.render(start)
	color := frame[0][0]
	if !active || color[2] <= color[1] || color[1] <= color[0] {
		t.Fatalf("mode core: %v", color)
	}
	frame, active = engine.render(start.Add(2 * time.Second))
	if active || frame != (usb.Frame{}) {
		t.Fatal("overlay did not expire")
	}
	engine.ModePulse([3]byte{255, 40, 65}, "legacy")
	engine.CancelModePulse()
	// Even a previously queued loop wake-up cannot re-create cancelled state.
	<-engine.pulses
	frame, active = engine.render(time.Now())
	if active || frame != (usb.Frame{}) {
		t.Fatal("cancelled overlay reappeared")
	}
}
