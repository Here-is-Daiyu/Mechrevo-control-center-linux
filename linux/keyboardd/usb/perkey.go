package usb

const (
	rowBlueOffset  = 1
	rowGreenOffset = 22
	rowRedOffset   = 43
	rowBufferSize  = 65
)

type RGB [3]byte
type Frame [NumRows][NumCols]RGB
type keyFrame [NumRows][rowBufferSize]byte

type CommitOptions struct {
	ForceFull         bool
	RestoreBrightness bool
	Brightness        byte
}

func packFrame(colors Frame) keyFrame {
	var frame keyFrame
	for row := 0; row < NumRows; row++ {
		for column := 0; column < NumCols; column++ {
			rgb := colors[row][column]
			frame[row][rowRedOffset+column] = rgb[0]
			frame[row][rowGreenOffset+column] = rgb[1]
			frame[row][rowBlueOffset+column] = rgb[2]
		}
	}
	return frame
}

func (d *Device) setFrameLocked(frame Frame) error {
	if d.frameValid && d.lastFrame == frame {
		return nil
	}
	d.frameValid = false
	packed := packFrame(frame)
	for row := byte(0); row < NumRows; row++ {
		if err := d.setRowIndexLocked(row); err != nil {
			return err
		}
		if err := d.writeBulkLocked(packed[row][:]); err != nil {
			return err
		}
	}
	d.lastFrame = frame
	d.frameValid = true
	return nil
}

func (d *Device) CommitFrame(frame Frame, options CommitOptions) error {
	d.mu.Lock()
	defer d.mu.Unlock()
	if options.ForceFull {
		d.frameValid = false
	}
	if err := d.setFrameLocked(frame); err != nil {
		return err
	}
	if options.RestoreBrightness {
		return d.ctrlWriteLocked([]byte{
			cmdSetBrightness, 0x02, options.Brightness, 0, 0, 0, 0, 0,
		})
	}
	return nil
}
