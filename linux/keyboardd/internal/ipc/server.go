package ipc

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"syscall"

	"github.com/mechrevo/control-center/keyboardd/internal/keyboard"
)

const maxRequestBytes = 64 * 1024

type Controller interface {
	SetWelcomeEffect(keyboard.WelcomeParams) (keyboard.Status, error)
	PreviewWelcomeEffect(keyboard.WelcomeParams) (keyboard.Status, error)
	Status() keyboard.Status
	SetFirmwareEffect(keyboard.FirmwareParams) (keyboard.Status, error)
	SetBrightness(int) (keyboard.Status, error)
	SetBrightnessStep(int) (keyboard.Status, error)
	SetCustomRipple(keyboard.CustomRippleParams) (keyboard.Status, error)
	SetIdleTimer(int) (keyboard.Status, error)
}

type Request struct {
	SchemaVersion int             `json:"schema_version"`
	ID            string          `json:"id"`
	Method        string          `json:"method"`
	Params        json.RawMessage `json:"params"`
}

type rpcError struct {
	Code           string `json:"code"`
	Message        string `json:"message"`
	OutcomeUnknown bool   `json:"outcome_unknown"`
}

type Response struct {
	SchemaVersion int              `json:"schema_version"`
	ID            string           `json:"id"`
	OK            bool             `json:"ok"`
	Result        *keyboard.Status `json:"result,omitempty"`
	Error         *rpcError        `json:"error,omitempty"`
}

type Server struct {
	controller  Controller
	mu          sync.Mutex
	listener    net.Listener
	lockFile    *os.File
	socketPath  string
	socketInfo  os.FileInfo
	connections map[net.Conn]bool
	handlers    sync.WaitGroup
	closing     bool
	stopOnce    sync.Once
	stopErr     error
	closeOnce   sync.Once
	closeErr    error
}

func NewServer(controller Controller) *Server {
	return &Server{
		controller:  controller,
		connections: make(map[net.Conn]bool),
	}
}

func errorResponse(id, code string, err error) Response {
	return Response{
		SchemaVersion: keyboard.SchemaVersion,
		ID:            id,
		OK:            false,
		Error:         &rpcError{Code: code, Message: err.Error()},
	}
}

func decodeStrict(raw json.RawMessage, target any) error {
	if len(raw) == 0 {
		raw = json.RawMessage(`{}`)
	}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(target); err != nil {
		return err
	}
	if err := decoder.Decode(&struct{}{}); err != io.EOF {
		return fmt.Errorf("params must contain one JSON object")
	}
	return nil
}

func (s *Server) Dispatch(request Request) Response {
	if request.SchemaVersion != keyboard.SchemaVersion {
		return errorResponse(request.ID, "unsupported-schema", fmt.Errorf(
			"schema_version must be %d", keyboard.SchemaVersion,
		))
	}
	if request.ID == "" || len(request.ID) > 128 {
		return errorResponse(request.ID, "invalid-request", fmt.Errorf("id must contain 1 to 128 characters"))
	}
	var status keyboard.Status
	var err error
	switch request.Method {
	case "Status":
		var params struct{}
		if err = decodeStrict(request.Params, &params); err == nil {
			status = s.controller.Status()
		}
	case "PreviewWelcomeEffect", "SetWelcomeEffect":
		var params keyboard.WelcomeParams
		if err = decodeStrict(request.Params, &params); err == nil {
			if request.Method == "PreviewWelcomeEffect" {
				status, err = s.controller.PreviewWelcomeEffect(params)
			} else {
				status, err = s.controller.SetWelcomeEffect(params)
			}
		}
	case "SetFirmwareEffect":
		var params keyboard.FirmwareParams
		if err = decodeStrict(request.Params, &params); err == nil {
			status, err = s.controller.SetFirmwareEffect(params)
		}
	case "SetBrightness":
		var params struct {
			Level int `json:"level"`
		}
		if err = decodeStrict(request.Params, &params); err == nil {
			status, err = s.controller.SetBrightness(params.Level)
		}
	case "SetBrightnessStep":
		var params struct {
			Step int `json:"step"`
		}
		if err = decodeStrict(request.Params, &params); err == nil {
			status, err = s.controller.SetBrightnessStep(params.Step)
		}
	case "SetCustomRipple":
		var params keyboard.CustomRippleParams
		if err = decodeStrict(request.Params, &params); err == nil {
			status, err = s.controller.SetCustomRipple(params)
		}
	case "SetIdleTimer":
		var params struct {
			Seconds int `json:"seconds"`
		}
		if err = decodeStrict(request.Params, &params); err == nil {
			status, err = s.controller.SetIdleTimer(params.Seconds)
		}
	case "PlayModeEffect":
		var params struct {
			Mode  string `json:"mode"`
			Style string `json:"style"`
		}
		if err = decodeStrict(request.Params, &params); err == nil {
			player, ok := s.controller.(interface {
				PlayModeEffectStyle(string, string) (keyboard.Status, error)
			})
			if !ok {
				err = fmt.Errorf("mode effect unavailable")
			} else {
				status, err = player.PlayModeEffectStyle(params.Mode, params.Style)
			}
		}
	default:
		return errorResponse(request.ID, "unknown-method", fmt.Errorf("unknown method %q", request.Method))
	}
	if err != nil {
		code := "invalid-params"
		if strings.Contains(err.Error(), "HID") || strings.Contains(err.Error(), "hardware") {
			code = "hardware-operation-failed"
		}
		response := errorResponse(request.ID, code, err)
		response.Error.OutcomeUnknown = keyboard.IsCommandOutcomeUnknown(err)
		return response
	}
	return Response{
		SchemaVersion: keyboard.SchemaVersion,
		ID:            request.ID,
		OK:            true,
		Result:        &status,
	}
}

func prepareSocketDirectory(path string) error {
	if !filepath.IsAbs(path) {
		return fmt.Errorf("socket path must be absolute")
	}
	directory := filepath.Dir(path)
	if err := os.MkdirAll(directory, 0o700); err != nil {
		return err
	}
	if err := os.Chmod(directory, 0o700); err != nil {
		return err
	}
	return nil
}

func acquireSocketOwnership(path string) (*os.File, error) {
	lockPath := path + ".lock"
	lockFile, err := os.OpenFile(
		lockPath, os.O_CREATE|os.O_RDWR|syscall.O_CLOEXEC, 0o600,
	)
	if err != nil {
		return nil, err
	}
	if err := os.Chmod(lockPath, 0o600); err != nil {
		_ = lockFile.Close()
		return nil, err
	}
	if err := syscall.Flock(int(lockFile.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		_ = lockFile.Close()
		return nil, fmt.Errorf("socket ownership lock is already held for %s: %w", path, err)
	}
	return lockFile, nil
}

func releaseSocketOwnership(lockFile *os.File) error {
	if lockFile == nil {
		return nil
	}
	unlockErr := syscall.Flock(int(lockFile.Fd()), syscall.LOCK_UN)
	closeErr := lockFile.Close()
	if unlockErr != nil {
		return unlockErr
	}
	return closeErr
}

func prepareSocket(path string) error {
	if err := prepareSocketDirectory(path); err != nil {
		return err
	}
	info, err := os.Lstat(path)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if info.Mode()&os.ModeSocket == 0 {
		return fmt.Errorf("refusing to replace non-socket path %s", path)
	}
	connection, dialErr := net.Dial("unix", path)
	if dialErr == nil {
		connection.Close()
		return fmt.Errorf("keyboard daemon is already listening on %s", path)
	}
	return os.Remove(path)
}

func removeOwnedSocket(path string, expected os.FileInfo) error {
	if path == "" {
		return nil
	}
	if expected == nil {
		return fmt.Errorf("socket identity is unavailable for %s", path)
	}
	current, err := os.Lstat(path)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("inspect socket path %s: %w", path, err)
	}
	if !os.SameFile(expected, current) {
		return fmt.Errorf("refusing to remove replaced socket path %s", path)
	}
	if err := os.Remove(path); err != nil {
		return fmt.Errorf("remove socket path %s: %w", path, err)
	}
	return nil
}

func (s *Server) Listen(path string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.closing {
		return fmt.Errorf("server is closed")
	}
	if s.listener != nil {
		return fmt.Errorf("server is already listening")
	}
	if err := prepareSocketDirectory(path); err != nil {
		return err
	}
	lockFile, err := acquireSocketOwnership(path)
	if err != nil {
		return err
	}
	if err := prepareSocket(path); err != nil {
		_ = releaseSocketOwnership(lockFile)
		return err
	}
	listener, err := net.Listen("unix", path)
	if err != nil {
		_ = releaseSocketOwnership(lockFile)
		return err
	}
	unixListener, ok := listener.(*net.UnixListener)
	if !ok {
		_ = listener.Close()
		_ = releaseSocketOwnership(lockFile)
		return fmt.Errorf("Unix socket listener has unexpected type %T", listener)
	}
	// net.UnixListener otherwise unlinks its original pathname from Close,
	// even when another same-UID process has replaced that pathname. Cleanup
	// below verifies the inode captured at successful Listen instead.
	unixListener.SetUnlinkOnClose(false)
	if err := os.Chmod(path, 0o600); err != nil {
		_ = listener.Close()
		_ = os.Remove(path)
		_ = releaseSocketOwnership(lockFile)
		return err
	}
	socketInfo, err := os.Lstat(path)
	if err != nil {
		_ = listener.Close()
		_ = os.Remove(path)
		_ = releaseSocketOwnership(lockFile)
		return fmt.Errorf("inspect created socket path %s: %w", path, err)
	}
	if socketInfo.Mode()&os.ModeSocket == 0 {
		_ = listener.Close()
		_ = releaseSocketOwnership(lockFile)
		return fmt.Errorf("created socket path was replaced before ownership commit: %s", path)
	}
	s.listener = listener
	s.lockFile = lockFile
	s.socketPath = path
	s.socketInfo = socketInfo
	return nil
}

func (s *Server) Serve() error {
	s.mu.Lock()
	listener := s.listener
	closing := s.closing
	s.mu.Unlock()
	if closing {
		return nil
	}
	if listener == nil {
		return fmt.Errorf("server is not listening")
	}
	for {
		connection, err := listener.Accept()
		if err != nil {
			if errors.Is(err, net.ErrClosed) {
				return nil
			}
			return err
		}
		s.mu.Lock()
		if s.closing {
			s.mu.Unlock()
			_ = connection.Close()
			return nil
		}
		s.connections[connection] = false
		s.handlers.Add(1)
		s.mu.Unlock()
		go func() {
			defer s.handlerDone(connection)
			s.serveConnection(connection)
		}()
	}
}

func (s *Server) handlerDone(connection net.Conn) {
	_ = connection.Close()
	s.mu.Lock()
	delete(s.connections, connection)
	s.mu.Unlock()
	s.handlers.Done()
}

func (s *Server) serveConnection(connection net.Conn) {
	reader := bufio.NewReader(io.LimitReader(connection, maxRequestBytes+1))
	line, err := reader.ReadBytes('\n')
	if err != nil && err != io.EOF {
		return
	}
	if !s.commitRequest(connection) {
		return
	}
	var response Response
	if len(line) > maxRequestBytes {
		response = errorResponse("", "request-too-large", fmt.Errorf("request exceeds %d bytes", maxRequestBytes))
	} else {
		var request Request
		decoder := json.NewDecoder(bytes.NewReader(line))
		decoder.DisallowUnknownFields()
		if err := decoder.Decode(&request); err != nil {
			response = errorResponse("", "invalid-json", err)
		} else if err := decoder.Decode(&struct{}{}); err != io.EOF {
			response = errorResponse("", "invalid-json", fmt.Errorf("request must contain one JSON object"))
		} else {
			response = s.Dispatch(request)
		}
	}
	_ = json.NewEncoder(connection).Encode(response)
}

func (s *Server) commitRequest(connection net.Conn) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.closing {
		return false
	}
	if _, exists := s.connections[connection]; !exists {
		return false
	}
	s.connections[connection] = true
	return true
}

// Stop closes ingress and drains accepted handlers while retaining ownership.
// The daemon must finish restoring and closing its hardware before Close.
func (s *Server) Stop() error {
	s.stopOnce.Do(func() {
		s.mu.Lock()
		s.closing = true
		listener := s.listener
		connections := make([]net.Conn, 0, len(s.connections))
		for connection, committed := range s.connections {
			if !committed {
				connections = append(connections, connection)
			}
		}
		s.mu.Unlock()

		var failures []error
		if listener != nil {
			if err := listener.Close(); err != nil {
				failures = append(failures, fmt.Errorf("close socket listener: %w", err))
			}
		}
		for _, connection := range connections {
			_ = connection.Close()
		}
		s.handlers.Wait()
		s.stopErr = errors.Join(failures...)
	})
	return s.stopErr
}

func (s *Server) Close() error {
	s.closeOnce.Do(func() {
		stopError := s.Stop()
		s.mu.Lock()
		lockFile := s.lockFile
		path := s.socketPath
		socketInfo := s.socketInfo
		s.mu.Unlock()

		failures := []error{stopError}
		if err := removeOwnedSocket(path, socketInfo); err != nil {
			failures = append(failures, err)
		}
		if err := releaseSocketOwnership(lockFile); err != nil {
			failures = append(failures, fmt.Errorf("release socket ownership: %w", err))
		}
		s.closeErr = errors.Join(failures...)
	})
	return s.closeErr
}
