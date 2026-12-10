package usb

import (
	"errors"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

type fakeActorDevice struct {
	mu           sync.Mutex
	active       int
	maxActive    int
	getCalls     int
	closeCalls   int
	firstEnter   chan struct{}
	releaseFirst chan struct{}
	closeEnter   chan struct{}
	releaseClose chan struct{}
}

func (f *fakeActorDevice) begin() int {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.active++
	if f.active > f.maxActive {
		f.maxActive = f.active
	}
	f.getCalls++
	return f.getCalls
}

func (f *fakeActorDevice) end() {
	f.mu.Lock()
	f.active--
	f.mu.Unlock()
}

func (f *fakeActorDevice) IsConnected() bool { return true }

func (f *fakeActorDevice) GetFWVersion() (string, error) { return "fixture", nil }

func (f *fakeActorDevice) GetEffect() (Effect, error) {
	call := f.begin()
	defer f.end()
	if call == 1 && f.firstEnter != nil {
		close(f.firstEnter)
		<-f.releaseFirst
	}
	return Effect{byte(call)}, nil
}

func (f *fakeActorDevice) SetEffect(
	byte, byte, byte, byte, byte, byte, bool,
) error {
	return nil
}

func (f *fakeActorDevice) SetBrightness(byte) error { return nil }

func (f *fakeActorDevice) TurnOff() error { return nil }

func (f *fakeActorDevice) EnableUserMode(byte) error { return nil }

func (f *fakeActorDevice) SupportsWelcome() bool                  { return false }
func (f *fakeActorDevice) WriteWelcome(WelcomeEffect) error       { return errActorClosed }
func (f *fakeActorDevice) CommitFrame(Frame, CommitOptions) error { return nil }

func (f *fakeActorDevice) Close() {
	f.mu.Lock()
	f.closeCalls++
	f.mu.Unlock()
	if f.closeEnter != nil {
		close(f.closeEnter)
		<-f.releaseClose
	}
}

func (f *fakeActorDevice) counts() (int, int, int) {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.maxActive, f.getCalls, f.closeCalls
}

func waitActorSignal(t *testing.T, signal <-chan struct{}, description string) {
	t.Helper()
	select {
	case <-signal:
	case <-time.After(time.Second):
		t.Fatalf("timed out waiting for %s", description)
	}
}

func waitActorQueueLength(t *testing.T, actor *Actor, length int) {
	t.Helper()
	deadline := time.Now().Add(time.Second)
	for len(actor.requests) != length {
		if time.Now().After(deadline) {
			t.Fatalf(
				"timed out waiting for actor queue length %d; got %d",
				length, len(actor.requests),
			)
		}
		time.Sleep(time.Millisecond)
	}
}

func TestNewActorRejectsNilDevice(t *testing.T) {
	if actor := NewActor(nil); actor != nil {
		t.Fatalf("NewActor(nil) = %v, want nil", actor)
	}
}

func TestActorSerializesCallsAndCloseDrainsAcceptedWork(t *testing.T) {
	device := &fakeActorDevice{
		firstEnter:   make(chan struct{}),
		releaseFirst: make(chan struct{}),
	}
	actor := newActor(device)
	firstDone := make(chan error, 1)
	secondDone := make(chan error, 1)
	go func() {
		_, err := actor.GetEffect()
		firstDone <- err
	}()
	waitActorSignal(t, device.firstEnter, "first device call")
	go func() {
		_, err := actor.GetEffect()
		secondDone <- err
	}()
	waitActorQueueLength(t, actor, 1)

	closed := make(chan struct{})
	go func() {
		actor.Close()
		close(closed)
	}()
	waitActorQueueLength(t, actor, 2)
	select {
	case <-closed:
		t.Fatal("actor close returned before accepted calls drained")
	default:
	}
	maxActive, calls, closeCalls := device.counts()
	if maxActive != 1 || calls != 1 || closeCalls != 0 {
		t.Fatalf(
			"blocked actor counts = active %d, calls %d, closes %d",
			maxActive, calls, closeCalls,
		)
	}

	close(device.releaseFirst)
	if err := <-firstDone; err != nil {
		t.Fatal(err)
	}
	if err := <-secondDone; err != nil {
		t.Fatal(err)
	}
	waitActorSignal(t, closed, "actor close")
	maxActive, calls, closeCalls = device.counts()
	if maxActive != 1 || calls != 2 || closeCalls != 1 {
		t.Fatalf(
			"final actor counts = active %d, calls %d, closes %d",
			maxActive, calls, closeCalls,
		)
	}
	if _, err := actor.GetEffect(); !errors.Is(err, errActorClosed) {
		t.Fatalf("post-close call error = %v", err)
	}
	_, calls, _ = device.counts()
	if calls != 2 {
		t.Fatalf("post-close call reached device: calls=%d", calls)
	}
}

func TestConcurrentActorCloseIsIdempotentAndTerminal(t *testing.T) {
	device := &fakeActorDevice{
		closeEnter:   make(chan struct{}),
		releaseClose: make(chan struct{}),
	}
	actor := newActor(device)
	const callers = 32
	ready := make(chan struct{})
	var returned atomic.Int32
	var wait sync.WaitGroup
	wait.Add(callers)
	for index := 0; index < callers; index++ {
		go func() {
			defer wait.Done()
			<-ready
			actor.Close()
			returned.Add(1)
		}()
	}
	close(ready)
	waitActorSignal(t, device.closeEnter, "device close")
	if _, err := actor.GetEffect(); !errors.Is(err, errActorClosed) {
		t.Fatalf("call during close error = %v", err)
	}
	_, calls, _ := device.counts()
	if calls != 0 || len(actor.requests) != 0 {
		t.Fatalf("call during close reached actor/device: queue=%d calls=%d", len(actor.requests), calls)
	}
	close(device.releaseClose)
	wait.Wait()
	if returned.Load() != callers {
		t.Fatalf("close returns = %d, want %d", returned.Load(), callers)
	}
	_, _, closeCalls := device.counts()
	if closeCalls != 1 {
		t.Fatalf("device close calls = %d, want 1", closeCalls)
	}
	select {
	case <-actor.done:
	default:
		t.Fatal("actor close returned before terminal done state")
	}
}
