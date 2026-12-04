package main

import (
	"errors"
	"net"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/mechrevo/control-center/keyboardd/internal/ipc"
	"github.com/mechrevo/control-center/keyboardd/internal/keyboard"
)

type fakeDaemonServer struct {
	serveResult chan error
	stopError   error
	stopCalls   int
}

func newFakeDaemonServer() *fakeDaemonServer {
	return &fakeDaemonServer{serveResult: make(chan error, 1)}
}

func (s *fakeDaemonServer) Serve() error {
	return <-s.serveResult
}

func (s *fakeDaemonServer) Stop() error {
	s.stopCalls++
	select {
	case s.serveResult <- nil:
	default:
	}
	return s.stopError
}

func TestSuperviseServerTreatsSignalAsCleanShutdown(t *testing.T) {
	server := newFakeDaemonServer()
	signals := make(chan os.Signal, 1)
	signals <- syscall.SIGTERM

	if err := superviseServer(server, signals); err != nil {
		t.Fatalf("signal shutdown failed: %v", err)
	}
	if server.stopCalls != 1 {
		t.Fatalf("server stop calls = %d, want 1", server.stopCalls)
	}
}

func TestSuperviseServerReportsUnexpectedExit(t *testing.T) {
	for _, fixture := range []struct {
		name   string
		result error
	}{
		{name: "nil", result: nil},
		{name: "error", result: errors.New("accept fixture failed")},
	} {
		t.Run(fixture.name, func(t *testing.T) {
			server := newFakeDaemonServer()
			server.serveResult <- fixture.result

			err := superviseServer(server, make(chan os.Signal))
			if err == nil || !strings.Contains(err.Error(), "unexpectedly") {
				t.Fatalf("unexpected exit error = %v", err)
			}
			if fixture.result != nil &&
				!strings.Contains(err.Error(), fixture.result.Error()) {
				t.Fatalf("serve error was lost: %v", err)
			}
			if server.stopCalls != 1 {
				t.Fatalf("server stop calls = %d, want 1", server.stopCalls)
			}
		})
	}
}

func TestSuperviseServerKeepsShutdownErrors(t *testing.T) {
	server := newFakeDaemonServer()
	server.stopError = errors.New("stop fixture failed")
	signals := make(chan os.Signal, 1)
	signals <- syscall.SIGINT

	err := superviseServer(server, signals)
	if err == nil || !strings.Contains(err.Error(), server.stopError.Error()) {
		t.Fatalf("stop error was lost: %v", err)
	}
}

func TestSuperviseServerRetainsOwnershipUntilHardwareCleanup(t *testing.T) {
	controller := keyboard.NewController(func() (keyboard.Hardware, error) {
		return nil, errors.New("test must not open hardware")
	}, "")
	t.Cleanup(func() { _ = controller.Close() })
	server := ipc.NewServer(controller)
	path := filepath.Join(t.TempDir(), "runtime", "keyboard.sock")
	if err := server.Listen(path); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = server.Close() })
	signals := make(chan os.Signal, 1)
	signals <- syscall.SIGTERM
	if err := superviseServer(server, signals); err != nil {
		t.Fatal(err)
	}
	if connection, err := net.DialTimeout("unix", path, time.Second); err == nil {
		_ = connection.Close()
		t.Fatal("stopped server accepted a new connection")
	}

	replacement := ipc.NewServer(controller)
	t.Cleanup(func() { _ = replacement.Close() })
	if err := replacement.Listen(path); err == nil || !strings.Contains(err.Error(), "ownership lock") {
		t.Fatalf("replacement acquired ownership before hardware cleanup: %v", err)
	}
	if err := controller.Close(); err != nil {
		t.Fatal(err)
	}
	if err := server.Close(); err != nil {
		t.Fatal(err)
	}
	if err := replacement.Listen(path); err != nil {
		t.Fatalf("replacement could not acquire ownership after cleanup: %v", err)
	}
}
