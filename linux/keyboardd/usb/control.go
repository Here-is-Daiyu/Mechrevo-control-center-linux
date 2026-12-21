package usb

import (
	"fmt"
	"log"
)

const (
	setReport = 0x09
	getReport = 0x01
	ctrlOut   = 0x21
	ctrlIn    = 0xA1
	reportVal = 0x0300
	reportIdx = 0x01
)

const (
	cmdSetEffect     = 8
	cmdSetBrightness = 9
	cmdRowIndex      = 22
	cmdGetFWVersion  = 128
	cmdGetEffect     = 136
)

type Effect [6]byte

// MaxBrightness bounds the raw HID field we send, not measured light output.
const MaxBrightness = 100

func ValidateBrightness(level int) error {
	if level < 0 || level > MaxBrightness {
		return fmt.Errorf("brightness must be between 0 and %d", MaxBrightness)
	}
	return nil
}

func (d *Device) ctrlWriteLocked(data []byte) error {
	if d.closed || d.dev == nil {
		return fmt.Errorf("USB device is closed")
	}
	buffer := make([]byte, 8)
	copy(buffer, data)
	n, err := d.dev.Control(ctrlOut, setReport, reportVal, reportIdx, buffer)
	if err == nil && n != len(buffer) {
		return fmt.Errorf("short HID write: %d/%d", n, len(buffer))
	}
	if err == nil {
		d.paceReportLocked()
	}
	return err
}

func (d *Device) ctrlReadLocked(data []byte) error {
	if d.closed || d.dev == nil {
		return fmt.Errorf("USB device is closed")
	}
	buffer := make([]byte, 8)
	count, err := d.dev.Control(ctrlIn, getReport, reportVal, reportIdx, buffer)
	if err != nil {
		return err
	}
	if count != len(buffer) {
		return fmt.Errorf("short HID read: %d/%d", count, len(buffer))
	}
	copy(data, buffer[:count])
	return nil
}

func (d *Device) SetEffect(control, effectID, speed, brightness, color, direction byte, save bool) error {
	if err := ValidateBrightness(int(brightness)); err != nil {
		return err
	}
	saveByte := byte(0)
	if save {
		saveByte = 1
	}
	data := []byte{cmdSetEffect, control, effectID, speed, brightness, color, direction, saveByte}
	if control == 0x01 {
		data = []byte{cmdSetEffect, 0x01, 0, 0, 0, 0, 0, 0}
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	if err := d.ctrlWriteLocked(data); err != nil {
		return err
	}
	d.frameValid = false
	return nil
}

func (d *Device) SetBrightness(level byte) error {
	if err := ValidateBrightness(int(level)); err != nil {
		return err
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.ctrlWriteLocked([]byte{cmdSetBrightness, 0x02, level, 0, 0, 0, 0, 0})
}

func (d *Device) TurnOff() error {
	return d.SetEffect(0x01, 0, 0, 0, 0, 0, false)
}

func (d *Device) EnableUserMode(brightness byte) error {
	if err := ValidateBrightness(int(brightness)); err != nil {
		return err
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	if err := d.ctrlWriteLocked([]byte{
		cmdSetEffect, 0x02, 0x33, 0, brightness, 0, 0, 0,
	}); err != nil {
		return err
	}
	d.frameValid = false
	return nil
}

func (d *Device) GetFWVersion() (string, error) {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.fwValid {
		return d.fwVersion, nil
	}
	var buffer [8]byte
	if err := d.ctrlWriteLocked([]byte{cmdGetFWVersion}); err != nil {
		return "", err
	}
	if err := d.ctrlReadLocked(buffer[:]); err != nil {
		return "", err
	}
	d.fwVersion = fmt.Sprintf("%d.%d.%d.%d", buffer[1], buffer[2], buffer[3], buffer[4])
	d.fwValid = true
	return d.fwVersion, nil
}

func (d *Device) GetEffect() (Effect, error) {
	var effect Effect
	var buffer [8]byte
	d.mu.Lock()
	defer d.mu.Unlock()
	if err := d.ctrlWriteLocked([]byte{cmdGetEffect}); err != nil {
		return effect, err
	}
	if err := d.ctrlReadLocked(buffer[:]); err != nil {
		return effect, err
	}
	// Restore already takes a snapshot. Keep the control byte of the first
	// reply for comparison after a cold start without an extra USB command.
	// Reopening a device can also produce this log. It is not flash readback.
	if d.welcome && !d.effectObserved {
		d.effectObserved = true
		log.Printf("first HID GetEffect after open (runtime) % x", buffer)
	}
	copy(effect[:], buffer[2:])
	return effect, nil
}

func (d *Device) setRowIndexLocked(row byte) error {
	return d.ctrlWriteLocked([]byte{cmdRowIndex, 0x00, row, 0, 0, 0, 0, 0})
}

func (d *Device) writeBulkLocked(data []byte) error {
	if d.out == nil {
		return fmt.Errorf("OUT endpoint is not open")
	}
	_, err := d.out.Write(data)
	if err == nil {
		d.paceReportLocked()
	}
	return err
}
