package ipc

import (
	"bufio"
	"encoding/json"
	"errors"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/mechrevo/control-center/keyboardd/internal/keyboard"
)

type fakeController struct {
	status keyboard.Status
	writes int
	err    error
}

type blockingController struct {
	entered chan struct{}
	release chan struct{}
}

func (b *blockingController) Status() keyboard.Status {
	close(b.entered)
	<-b.release
	return keyboard.Status{SchemaVersion: 1, Available: true}
}
func (b *blockingController) SetFirmwareEffect(_ keyboard.FirmwareParams) (keyboard.Status, error) {
	return keyboard.Status{}, nil
}
func (b *blockingController) SetBrightness(_ int) (keyboard.Status, error) {
	return keyboard.Status{}, nil
}
func (b *blockingController) SetBrightnessStep(_ int) (keyboard.Status, error) {
	return keyboard.Status{}, nil
}
func (b *blockingController) SetCustomRipple(_ keyboard.CustomRippleParams) (keyboard.Status, error) {
	return keyboard.Status{}, nil
}
func (b *blockingController) SetWelcomeEffect(keyboard.WelcomeParams) (keyboard.Status, error) {
	return keyboard.Status{}, nil
}
func (b *blockingController) PreviewWelcomeEffect(keyboard.WelcomeParams) (keyboard.Status, error) {
	return keyboard.Status{}, nil
}
func (b *blockingController) SetIdleTimer(_ int) (keyboard.Status, error) {
	return keyboard.Status{}, nil
}

func (f *fakeController) Status() keyboard.Status { return f.status }
func (f *fakeController) SetFirmwareEffect(_ keyboard.FirmwareParams) (keyboard.Status, error) {
	f.writes++
	return f.status, f.err
}
func (f *fakeController) SetBrightness(_ int) (keyboard.Status, error) {
	f.writes++
	return f.status, f.err
}
func (f *fakeController) SetBrightnessStep(step int) (keyboard.Status, error) {
	f.status.BrightnessStep = step
	return f.status, f.err
}
func (f *fakeController) SetCustomRipple(_ keyboard.CustomRippleParams) (keyboard.Status, error) {
	f.writes++
	return f.status, f.err
}
func (f *fakeController) SetWelcomeEffect(keyboard.WelcomeParams) (keyboard.Status, error) {
	return keyboard.Status{}, nil
}
func (f *fakeController) PreviewWelcomeEffect(keyboard.WelcomeParams) (keyboard.Status, error) {
	return f.status, f.err
}
func (f *fakeController) SetIdleTimer(_ int) (keyboard.Status, error) {
	f.writes++
	return f.status, f.err
}

func TestDispatchIsVersionedAndStrict(t *testing.T) {
	controller := &fakeController{status: keyboard.Status{SchemaVersion: 1, Available: true}}
	server := NewServer(controller)
	valid := server.Dispatch(Request{
		SchemaVersion: 1, ID: "status-1", Method: "Status", Params: json.RawMessage(`{}`),
	})
	if !valid.OK || valid.Result == nil || !valid.Result.Available {
		t.Fatalf("valid response = %+v", valid)
	}
	step := server.Dispatch(Request{
		SchemaVersion: 1, ID: "step", Method: "SetBrightnessStep", Params: json.RawMessage(`{"step":15}`),
	})
	if !step.OK || step.Result.BrightnessStep != 15 || controller.writes != 0 {
		t.Fatalf("step-only response = %+v", step)
	}
	unknown := server.Dispatch(Request{
		SchemaVersion: 1, ID: "bad-1", Method: "Apply", Params: json.RawMessage(`{}`),
	})
	if unknown.OK || unknown.Error == nil || unknown.Error.Code != "unknown-method" {
		t.Fatalf("unknown response = %+v", unknown)
	}
	extra := server.Dispatch(Request{
		SchemaVersion: 1, ID: "bad-2", Method: "SetBrightness",
		Params: json.RawMessage(`{"level":20,"offset":1}`),
	})
	if extra.OK || controller.writes != 0 {
		t.Fatalf("unexpected params reached controller: %+v", extra)
	}
	old := server.Dispatch(Request{
		SchemaVersion: 0, ID: "bad-3", Method: "Status", Params: json.RawMessage(`{}`),
	})
	if old.OK || old.Error.Code != "unsupported-schema" {
		t.Fatalf("old schema response = %+v", old)
	}
	ripple := server.Dispatch(Request{
		SchemaVersion: 1, ID: "ripple-1", Method: "SetCustomRipple",
		Params: json.RawMessage(`{"speed":0.05,"brightness":25,"color":[56,189,248],"decay":0.92,"length":12}`),
	})
	if !ripple.OK || controller.writes != 1 {
		t.Fatalf("custom ripple response = %+v, writes=%d", ripple, controller.writes)
	}
	idle := server.Dispatch(Request{
		SchemaVersion: 1, ID: "idle-1", Method: "SetIdleTimer",
		Params: json.RawMessage(`{"seconds":10}`),
	})
	if !idle.OK || controller.writes != 2 {
		t.Fatalf("idle timer response = %+v, writes=%d", idle, controller.writes)
	}
	controller.err = errors.New("known controller fixture failure")
	knownFailure := server.Dispatch(Request{
		SchemaVersion: 1, ID: "known-failure", Method: "SetBrightness",
		Params: json.RawMessage(`{"level":20}`),
	})
	if knownFailure.OK || knownFailure.Error == nil ||
		knownFailure.Error.OutcomeUnknown {
		t.Fatalf("known failure response = %+v", knownFailure)
	}
	controller.err = &keyboard.CommandOutcomeUnknownError{
		Err: errors.New("rollback fixture failure"),
	}
	unknownFailure := server.Dispatch(Request{
		SchemaVersion: 1, ID: "unknown-failure", Method: "SetBrightness",
		Params: json.RawMessage(`{"level":20}`),
	})
	if unknownFailure.OK || unknownFailure.Error == nil ||
		!unknownFailure.Error.OutcomeUnknown {
		t.Fatalf("unknown failure response = %+v", unknownFailure)
	}
}

func TestPrivateUnixSocketRoundTrip(t *testing.T) {
	controller := &fakeController{status: keyboard.Status{
		SchemaVersion: 1, Available: true, Connected: false,
	}}
	server := NewServer(controller)
	path := filepath.Join(t.TempDir(), "runtime", "keyboard.sock")
	if err := server.Listen(path); err != nil {
		t.Fatal(err)
	}
	defer server.Close()
	served := make(chan error, 1)
	go func() { served <- server.Serve() }()

	connection, err := net.DialTimeout("unix", path, time.Second)
	if err != nil {
		t.Fatal(err)
	}
	defer connection.Close()
	if _, err := connection.Write([]byte(`{"schema_version":1,"id":"smoke","method":"Status","params":{}}` + "\n")); err != nil {
		t.Fatal(err)
	}
	var response Response
	if err := json.NewDecoder(bufio.NewReader(connection)).Decode(&response); err != nil {
		t.Fatal(err)
	}
	if !response.OK || response.ID != "smoke" || response.Result == nil {
		t.Fatalf("response = %+v", response)
	}
}

func TestCloseDisconnectsConnectionWithoutCommittedRequest(t *testing.T) {
	server := NewServer(&fakeController{})
	path := filepath.Join(t.TempDir(), "runtime", "keyboard.sock")
	if err := server.Listen(path); err != nil {
		t.Fatal(err)
	}
	served := make(chan error, 1)
	go func() { served <- server.Serve() }()

	connection, err := net.DialTimeout("unix", path, time.Second)
	if err != nil {
		t.Fatal(err)
	}
	defer connection.Close()
	deadline := time.Now().Add(time.Second)
	for {
		server.mu.Lock()
		accepted := len(server.connections) == 1
		server.mu.Unlock()
		if accepted {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("connection was not accepted")
		}
		time.Sleep(time.Millisecond)
	}

	closed := make(chan error, 1)
	go func() { closed <- server.Close() }()
	select {
	case err := <-closed:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(time.Second):
		t.Fatal("uncommitted connection blocked server close")
	}
	select {
	case err := <-served:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(time.Second):
		t.Fatal("Serve did not stop with Close")
	}

	guarded := NewServer(&fakeController{})
	guardedPath := filepath.Join(t.TempDir(), "runtime", "keyboard.sock")
	if err := guarded.Listen(guardedPath); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(guardedPath, guardedPath+".detached"); err != nil {
		t.Fatal(err)
	}
	sentinel := []byte("do not delete replacement")
	if err := os.WriteFile(guardedPath, sentinel, 0o600); err != nil {
		t.Fatal(err)
	}
	closeError := guarded.Close()
	if closeError == nil ||
		!strings.Contains(closeError.Error(), "refusing to remove replaced socket path") {
		t.Fatalf("replaced socket close error = %v", closeError)
	}
	contents, err := os.ReadFile(guardedPath)
	if err != nil {
		t.Fatalf("replacement path was removed: %v", err)
	}
	if string(contents) != string(sentinel) {
		t.Fatalf("replacement contents = %q", contents)
	}
	if repeated := guarded.Close(); repeated == nil || repeated.Error() != closeError.Error() {
		t.Fatalf("repeated close error = %v, want %v", repeated, closeError)
	}
	successor := NewServer(&fakeController{})
	listenError := successor.Listen(guardedPath)
	if listenError == nil ||
		strings.Contains(listenError.Error(), "ownership lock") ||
		!strings.Contains(listenError.Error(), "refusing to replace non-socket path") {
		t.Fatalf("ownership after failed cleanup = %v", listenError)
	}
}

func TestCloseStopsIngressAndWaitsForAcceptedHandler(t *testing.T) {
	controller := &blockingController{
		entered: make(chan struct{}),
		release: make(chan struct{}),
	}
	server := NewServer(controller)
	path := filepath.Join(t.TempDir(), "runtime", "keyboard.sock")
	if err := server.Listen(path); err != nil {
		t.Fatal(err)
	}
	served := make(chan error, 1)
	go func() { served <- server.Serve() }()

	connection, err := net.DialTimeout("unix", path, time.Second)
	if err != nil {
		t.Fatal(err)
	}
	defer connection.Close()
	if _, err := connection.Write([]byte(
		`{"schema_version":1,"id":"blocked","method":"Status","params":{}}` + "\n",
	)); err != nil {
		t.Fatal(err)
	}
	select {
	case <-controller.entered:
	case <-time.After(time.Second):
		t.Fatal("accepted handler did not enter controller")
	}

	closed := make(chan error, 1)
	go func() { closed <- server.Close() }()
	select {
	case err := <-closed:
		t.Fatalf("server closed before accepted handler drained: %v", err)
	case <-time.After(25 * time.Millisecond):
	}
	if _, err := net.DialTimeout("unix", path, 25*time.Millisecond); err == nil {
		t.Fatal("server accepted a new connection after close began")
	}
	replacement := NewServer(&fakeController{})
	if err := replacement.Listen(path); err == nil || !strings.Contains(err.Error(), "ownership lock") {
		t.Fatalf("replacement acquired socket before handler drain: %v", err)
	}
	close(controller.release)
	select {
	case err := <-closed:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(time.Second):
		t.Fatal("server did not finish after accepted handler returned")
	}
	var response Response
	if err := json.NewDecoder(bufio.NewReader(connection)).Decode(&response); err != nil {
		t.Fatalf("accepted request lost its terminal response: %v", err)
	}
	if !response.OK || response.ID != "blocked" || response.Result == nil {
		t.Fatalf("accepted request response = %+v", response)
	}
	select {
	case err := <-served:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(time.Second):
		t.Fatal("Serve did not stop with Close")
	}
	if err := replacement.Listen(path); err != nil {
		t.Fatalf("replacement did not acquire socket after drain: %v", err)
	}
	if err := replacement.Close(); err != nil {
		t.Fatal(err)
	}
	if err := server.Listen(filepath.Join(t.TempDir(), "new.sock")); err == nil {
		t.Fatal("closed server allowed Listen")
	}
}
