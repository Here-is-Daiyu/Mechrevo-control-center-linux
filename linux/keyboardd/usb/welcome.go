package usb

import (
	"fmt"
	"log"
	"os"
	"strings"
)

// WelcomeEffect is encoded for the ITE8291 rev 0.03 on the MRO57.
type WelcomeEffect struct {
	Effect, Speed, Brightness, Direction byte
	Colors                               [][3]byte
}

func welcomePlatform() bool {
	board, _ := os.ReadFile("/sys/class/dmi/id/board_name")
	bios, _ := os.ReadFile("/sys/class/dmi/id/bios_version")
	return strings.TrimSpace(string(board)) == "CANGLONG Series-X6xR55xY" &&
		strings.TrimSpace(string(bios)) == "N.1.40MRO57"
}

func (d *Device) SupportsWelcome() bool {
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.welcome && !d.closed
}

// Direct HID trial from L-Mechrevo WriteFirmwareWelcome, revision 2f019b93.
// Separate from the OEM RGBKeyboard08 variable (index 8, DC light at
// byte 7). Neither transfer completion nor a daily 0x88 proves persistence.
// gousb transfers the eight payload bytes without the Windows report ID.
func (w WelcomeEffect) send(write func([]byte) error) error {
	if err := ValidateBrightness(int(w.Brightness)); err != nil {
		return err
	}
	if len(w.Colors) > 7 {
		return fmt.Errorf("at most seven welcome slots are supported")
	}
	var reports [][8]byte
	for index, rgb := range w.Colors {
		reports = append(reports, [8]byte{0x14, 0, byte(index + 1), rgb[0], rgb[1], rgb[2], 0, 1})
	}
	reports = append(reports, [8]byte{8, 3, w.Effect, w.Speed, w.Brightness, 1, w.Direction, 1},
		[8]byte{0x1a, 0, 1, 4, 0, 0, 0, 1})
	for index, report := range reports {
		err := write(report[:])
		log.Printf("welcome HID report %d/%d % x: %v", index+1, len(reports), report, err)
		if err != nil {
			return fmt.Errorf("welcome HID report %d/%d: %w", index+1, len(reports), err)
		}
	}
	return nil
}

func (d *Device) WriteWelcome(w WelcomeEffect) error {
	d.mu.Lock()
	defer d.mu.Unlock()
	if !d.welcome || d.closed {
		return fmt.Errorf("welcome HID unavailable on this device")
	}
	d.frameValid = false
	return w.send(d.ctrlWriteLocked)
}

func (a *Actor) SupportsWelcome() bool {
	value, err := a.call(func(device actorDevice) (any, error) {
		return device.SupportsWelcome(), nil
	})
	return err == nil && value.(bool)
}

func (a *Actor) WriteWelcome(w WelcomeEffect) error {
	_, err := a.call(func(device actorDevice) (any, error) {
		return nil, device.WriteWelcome(w)
	})
	return err
}
