package keyboard

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"log"
	"os"
	"syscall"
	"time"

	"github.com/mechrevo/control-center/keyboardd/usb"
)

const backlightDevice = "/dev/mechrevo-kbd-backlight"

// All reports and changes run under Controller.mu. Only the request reader
// waits outside the lock. The LED driver never touches USB.
type backlightSession struct {
	device   io.ReadWriteCloser
	last     int
	applying bool
}

// See kernel/mechrevo_kbd_backlight.h. Sequence zero publishes a local
// change. Nonzero sequences complete exactly one sysfs request.
func (b *backlightSession) report(sequence uint32, level int) error {
	var message [8]byte
	binary.LittleEndian.PutUint32(message[:4], sequence)
	binary.LittleEndian.PutUint32(message[4:], uint32(level)) // -1 rejects a failed request
	n, err := b.device.Write(message[:])
	if err != nil {
		return err
	}
	if n != len(message) {
		return io.ErrShortWrite
	}
	if level >= 0 {
		b.last = level
	}
	return nil
}

func (c *Controller) publishStatusLocked(status Status) {
	// The system slider represents the selected daily level. Neither idle
	// blanking nor a temporary preview is a change to that level.
	if status.HIDEffectReadback && status.Effect != nil && !status.ModeEffect.Active && !status.Recovery.Pending &&
		(status.Mode == "custom" || status.Mode == "firmware") {
		c.publishLevelLocked(status.Effect.Brightness)
	}
}

func (c *Controller) publishLevelLocked(level int) {
	b := c.backlight
	if b == nil || b.applying || level == b.last || usb.ValidateBrightness(level) != nil {
		return
	}
	if err := b.report(0, level); err != nil {
		log.Printf("publish keyboard backlight: %v", err)
		_ = b.device.Close() // Interrupt Read and reconnect.
	}
}

func (c *Controller) applyBacklight(b *backlightSession, sequence uint32, level int) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	if sequence == 0 || c.closed || c.backlight != b {
		return fmt.Errorf("invalid keyboard backlight request")
	}
	b.applying = true
	status, err := c.setBrightnessLocked(level, 0)
	b.applying = false
	if err != nil {
		log.Printf("system keyboard brightness %d: %v", level, err)
		if IsCommandOutcomeUnknown(err) {
			// Do not claim the old brightness was restored if rollback failed.
			// Disconnecting disables LED writes until a fresh HID read-back.
			return err
		}
		return b.report(sequence, -1)
	}
	if status.LastError != "" {
		log.Printf("system keyboard brightness: %s", status.LastError)
	}
	return b.report(sequence, status.Effect.Brightness)
}

func (c *Controller) serveBacklight(ctx context.Context, device io.ReadWriteCloser) error {
	defer device.Close()
	stop := context.AfterFunc(ctx, func() { _ = device.Close() })
	defer stop()
	b := &backlightSession{device: device, last: -1}
	c.mu.Lock()
	c.backlight = b
	c.publishStatusLocked(c.statusLocked())
	c.mu.Unlock()
	defer func() {
		c.mu.Lock()
		c.backlight = nil
		c.mu.Unlock()
	}()
	for ctx.Err() == nil {
		var request [8]byte
		if _, err := io.ReadFull(device, request[:]); err != nil {
			return err
		}
		sequence := binary.LittleEndian.Uint32(request[:4])
		level := binary.LittleEndian.Uint32(request[4:])
		if ctx.Err() == nil {
			if err := c.applyBacklight(b, sequence, int(level)); err != nil {
				return err
			}
		}
	}
	return ctx.Err()
}

// StartBacklight tolerates older kernels and late uaccess grants. Once
// connected the only wakeup is an LED request, never a USB polling timer.
func (c *Controller) StartBacklight(ctx context.Context) <-chan struct{} {
	done := make(chan struct{})
	go func() {
		defer close(done)
		var previous string
		for ctx.Err() == nil {
			device, err := os.OpenFile(backlightDevice, os.O_RDWR|syscall.O_NONBLOCK, 0)
			if err == nil {
				previous = ""
				err = c.serveBacklight(ctx, device)
			}
			if ctx.Err() != nil {
				return
			}
			if err != nil && !errors.Is(err, os.ErrNotExist) && err.Error() != previous {
				previous = err.Error()
				log.Printf("keyboard backlight bridge: %v", err)
			}
			select {
			case <-ctx.Done():
				return
			case <-time.After(5 * time.Second):
			}
		}
	}()
	return done
}
