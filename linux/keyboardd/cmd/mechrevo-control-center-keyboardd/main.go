package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"

	"github.com/mechrevo/control-center/keyboardd/internal/input"
	"github.com/mechrevo/control-center/keyboardd/internal/ipc"
	"github.com/mechrevo/control-center/keyboardd/internal/keyboard"
	"github.com/mechrevo/control-center/keyboardd/internal/keymap"
	"github.com/mechrevo/control-center/keyboardd/internal/power"
)

type daemonServer interface {
	Serve() error
	Stop() error
}

func defaultSocketPath() (string, error) {
	runtimeDirectory := os.Getenv("XDG_RUNTIME_DIR")
	if runtimeDirectory == "" {
		return "", fmt.Errorf("XDG_RUNTIME_DIR is not set")
	}
	return filepath.Join(runtimeDirectory, "mechrevo-control-center", "keyboard.sock"), nil
}

func defaultConfigPath() (string, error) {
	configDirectory, err := os.UserConfigDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(configDirectory, "mechrevo-control-center", "keyboard.json"), nil
}

func run() (runError error) {
	defaultSocket, err := defaultSocketPath()
	if err != nil {
		return err
	}
	defaultConfig, err := defaultConfigPath()
	if err != nil {
		return err
	}
	socketPath := flag.String("socket", defaultSocket, "private Unix socket path")
	configPath := flag.String("config", defaultConfig, "keyboard state path")
	legacyConfig := flag.String("legacy-config", "", "legacy keyboard-light config to migrate once")
	keymapPath := flag.String(
		"keymap", "/usr/share/mechrevo-control-center/keymap_phys.json",
		"physical keyboard layout",
	)
	noRestore := flag.Bool("no-restore", false, "do not restore the last verified firmware effect")
	noInput := flag.Bool("no-input", false, "disable evdev input capture")
	flag.Parse()

	layout, err := keymap.Load(*keymapPath)
	if err != nil {
		return fmt.Errorf("load keymap: %w", err)
	}
	controller := keyboard.NewController(keyboard.DefaultOpener, *configPath)
	controller.ConfigureLayout(layout)
	server := ipc.NewServer(controller)
	if err := server.Listen(*socketPath); err != nil {
		return fmt.Errorf("listen on %s: %w", *socketPath, err)
	}
	// Acquire ownership before Restore can open HID, and release it only after
	// the input monitor and controller cleanup below have finished.
	defer func() {
		if closeError := server.Close(); closeError != nil {
			runError = errors.Join(
				runError, fmt.Errorf("server close failed: %w", closeError),
			)
		}
	}()
	defer func() {
		if closeError := controller.Close(); closeError != nil {
			runError = errors.Join(
				runError,
				fmt.Errorf("keyboard controller close failed: %w", closeError),
			)
		}
	}()
	if !*noRestore {
		var restoreError error
		if *legacyConfig != "" {
			restoreError = controller.RestoreWithLegacy(*legacyConfig)
		} else {
			restoreError = controller.Restore()
		}
		if restoreError != nil {
			log.Printf("restore incomplete: %v", restoreError)
		}
	}

	inputContext, cancelInput := context.WithCancel(context.Background())
	backlightDone := controller.StartBacklight(inputContext)
	powerDone := power.Start(inputContext, controller.ObservePowerTransition)
	inputDone := make(chan struct{})
	if *noInput {
		close(inputDone)
	} else {
		activities := make(chan input.Activity, 256)
		monitorStatuses := make(chan input.Status, 8)
		readersDone := input.Start(inputContext, activities, monitorStatuses)
		go func() {
			defer close(inputDone)
			for {
				select {
				case <-inputContext.Done():
					<-readersDone
					return
				case activity := <-activities:
					controller.ObserveActivity(activity.PhysicalKey)
					if activity.BrightnessDirection != 0 {
						status, err := controller.StepBrightness(activity.BrightnessDirection)
						if err != nil {
							log.Printf("Fn keyboard brightness: %v", err)
						} else if status.LastError != "" {
							log.Printf("Fn keyboard brightness: %s", status.LastError)
						}
					}
				case status := <-monitorStatuses:
					controller.SetInputMonitoring(status.DeviceCount)
				}
			}
		}()
	}
	defer func() {
		cancelInput()
		<-backlightDone
		<-powerDone
		<-inputDone
		controller.SetInputMonitoring(0)
	}()

	log.Printf("listening on %s", *socketPath)

	signals := make(chan os.Signal, 1)
	signal.Notify(signals, syscall.SIGINT, syscall.SIGTERM)
	defer signal.Stop(signals)
	return superviseServer(server, signals)
}

func superviseServer(server daemonServer, signals <-chan os.Signal) error {
	done := make(chan error, 1)
	go func() { done <- server.Serve() }()
	select {
	case received := <-signals:
		log.Printf("stopping after %s", received)
		stopError := server.Stop()
		serveError := <-done
		var failures []error
		if stopError != nil {
			failures = append(
				failures, fmt.Errorf("server stop failed: %w", stopError),
			)
		}
		if serveError != nil {
			failures = append(
				failures,
				fmt.Errorf("server stopped during shutdown: %w", serveError),
			)
		}
		return errors.Join(failures...)
	case err := <-done:
		unexpected := errors.New("server stopped unexpectedly")
		if err != nil {
			unexpected = fmt.Errorf("server stopped unexpectedly: %w", err)
		}
		stopError := server.Stop()
		if stopError != nil {
			return errors.Join(
				unexpected, fmt.Errorf("server stop failed: %w", stopError),
			)
		}
		return unexpected
	}
}

func main() {
	log.SetFlags(log.Ldate | log.Ltime | log.Lmsgprefix)
	log.SetPrefix("keyboardd: ")
	if err := run(); err != nil {
		log.Printf("%v", err)
		os.Exit(1)
	}
}
