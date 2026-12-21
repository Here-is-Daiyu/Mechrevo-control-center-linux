package keyboard

import (
	"context"
	"encoding/binary"
	"net"
	"path/filepath"
	"testing"
	"time"

	"github.com/mechrevo/control-center/keyboardd/usb"
)

func TestFnStepUsesReadbackAndPersistsWithoutChangingEffect(t *testing.T) {
	h := &fakeHardware{connected: true, effect: usb.Effect{3, 4, 0, 5, 0x12, 0}}
	path := filepath.Join(t.TempDir(), "keyboard.json")
	open := func() (Hardware, error) { return h, nil }
	c := NewController(open, path)
	for _, step := range []int{-1, 0, 101} {
		if _, err := c.SetBrightnessStep(step); err == nil {
			t.Fatalf("accepted step %d", step)
		}
	}
	for _, want := range []int{20, 40, 60, 80, 100, 100} {
		status, err := c.StepBrightness(1)
		if err != nil || status.Effect.Brightness != want || status.BrightnessStep != 20 {
			t.Fatalf("step up to %d: %+v, %v", want, status, err)
		}
	}
	if h.brightnessCalls != 5 || h.setEffectCalls != 0 || h.effect != (usb.Effect{3, 4, 100, 5, 0x12, 0}) {
		t.Fatalf("unexpected writes or RGB change: %+v", h)
	}
	if _, err := c.SetBrightnessStep(30); err != nil || h.brightnessCalls != 5 || h.setEffectCalls != 0 {
		t.Fatalf("saving step wrote HID or failed: %v", err)
	}
	h.effect[2] = 67 // External change, not the saved level of 100.
	for _, want := range []int{60, 30, 0, 0} {
		if _, err := c.StepBrightness(-1); err != nil || int(h.effect[2]) != want {
			t.Fatalf("step down to %d: %v, %v", want, h.effect, err)
		}
	}
	c.Close()
	h.connected = true
	c = NewController(open, path)
	defer c.Close()
	if err := c.Restore(); err != nil {
		t.Fatal(err)
	}
	if status, err := c.StepBrightness(1); err != nil || status.Effect.Brightness != 30 {
		t.Fatalf("restored step: %+v, %v", status, err)
	}
}

// Simulate the kernel end of the duplex device. Every request must get
// exactly one reply, including a rejected write after HID rollback.
func TestBacklightRoundTripPreservesRipple(t *testing.T) {
	h := &fakeHardware{connected: true}
	c := recoveryController(t, func() (Hardware, error) { return h, nil })
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	driver, daemon := net.Pipe()
	defer driver.Close()
	driver.SetDeadline(time.Now().Add(3 * time.Second))
	done := make(chan error, 1)
	go func() { done <- c.serveBacklight(ctx, daemon) }()
	read := func(want [2]uint32) {
		t.Helper()
		var got [2]uint32
		if err := binary.Read(driver, binary.LittleEndian, &got); err != nil || got != want {
			t.Fatalf("LED reply %v, %v; want %v", got, err, want)
		}
	}
	read([2]uint32{0, 33})
	if !c.Status().SystemBacklight || h.brightnessCalls != 0 {
		t.Fatal("initial sync must only publish read-back")
	}
	request := func(seq, level, result uint32) {
		t.Helper()
		if err := binary.Write(driver, binary.LittleEndian, [2]uint32{seq, level}); err != nil {
			t.Fatal(err)
		}
		read([2]uint32{seq, result})
	}
	renderer := c.renderer
	request(1, 0, 0)
	request(2, 83, 83)
	if status := c.Status(); status.CustomRipple.Brightness != 83 || c.renderer != renderer ||
		status.CustomRipple.Color != ([3]byte{56, 189, 248}) || h.userModeCalls != 1 {
		t.Fatalf("system slider replaced the active renderer: %+v", status)
	}
	stepped := make(chan error, 1)
	go func() { _, err := c.StepBrightness(-1); stepped <- err }()
	read([2]uint32{0, 80})
	if err := <-stepped; err != nil {
		t.Fatal(err)
	}
	h.brightnessMisses = 1
	request(3, 100, ^uint32(0))
	if status := c.Status(); status.Mode != "custom" || status.Effect.Brightness != 80 {
		t.Fatalf("failed LED request changed RGB: %+v", status)
	}
	cancel()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("shutdown blocked on LED read")
	}
	if c.Status().SystemBacklight {
		t.Fatal("bridge remained attached")
	}
}
