// Package usb owns the ITE8291 rev 0.03 USB interface.
package usb

import (
	"fmt"
	"strings"
	"sync"
	"time"

	"github.com/google/gousb"
)

const (
	VendorID = 0x048D
	Revision = 0x0003
	IfaceNum = 1
	AltNum   = 0
	NumRows  = 6
	NumCols  = 21
)

const defaultReportDelay = 250 * time.Microsecond

var ProductIDs = []gousb.ID{0x6004, 0x6006, 0x600B, 0xCE00}

type Device struct {
	ctx     *gousb.Context
	dev     *gousb.Device
	cfg     *gousb.Config
	handle  *gousb.Interface
	out     *gousb.OutEndpoint
	mu      sync.Mutex
	closed  bool
	welcome bool

	reportDelay    time.Duration
	lastFrame      Frame
	frameValid     bool
	fwVersion      string
	fwValid        bool
	effectObserved bool
}

func New() (*Device, error) {
	ctx, err := newContext()
	if err != nil {
		return nil, err
	}
	dev, err := findDevice(ctx)
	if err != nil {
		ctx.Close()
		return nil, err
	}
	cfg, handle, out, err := openDevice(dev)
	if err != nil {
		dev.Close()
		ctx.Close()
		return nil, fmt.Errorf("open ITE8291: %w", err)
	}
	return &Device{
		ctx: ctx, dev: dev, cfg: cfg, handle: handle, out: out,
		reportDelay: defaultReportDelay,
		welcome:     dev.Desc.Product == 0x600b && welcomePlatform(),
	}, nil
}

func newContext() (ctx *gousb.Context, err error) {
	defer func() {
		if recovered := recover(); recovered != nil {
			err = fmt.Errorf("libusb init failed: %v", recovered)
		}
	}()
	return gousb.NewContext(), nil
}

func findDevice(ctx *gousb.Context) (*gousb.Device, error) {
	matched := false
	var unsupported []string
	devices, err := ctx.OpenDevices(func(desc *gousb.DeviceDesc) bool {
		if desc.Vendor != VendorID || !supportedProductID(desc.Product) {
			return false
		}
		if desc.Device != gousb.BCD(Revision) {
			unsupported = append(unsupported,
				fmt.Sprintf("pid=0x%04x rev=%s", desc.Product, desc.Device))
			return false
		}
		matched = true
		return true
	})
	if len(devices) > 0 {
		for _, device := range devices[1:] {
			device.Close()
		}
		return devices[0], nil
	}
	if matched && err != nil {
		return nil, fmt.Errorf(
			"ITE8291 rev 0.03 found but cannot be opened: %w; check udev or another owner",
			err,
		)
	}
	if len(unsupported) > 0 {
		return nil, fmt.Errorf(
			"unsupported ITE8291 revision(s): %s; expected 0x%04x",
			strings.Join(unsupported, ", "), Revision,
		)
	}
	if err != nil {
		return nil, fmt.Errorf("USB enumeration failed: %w", err)
	}
	return nil, fmt.Errorf(
		"no ITE8291 rev 0.03 found (vid=0x%04x, pids=%s)",
		VendorID, supportedProductIDs(),
	)
}

func supportedProductID(product gousb.ID) bool {
	for _, supported := range ProductIDs {
		if product == supported {
			return true
		}
	}
	return false
}

func supportedProductIDs() string {
	values := make([]string, 0, len(ProductIDs))
	for _, product := range ProductIDs {
		values = append(values, fmt.Sprintf("0x%04x", product))
	}
	return strings.Join(values, ",")
}

func openDevice(dev *gousb.Device) (*gousb.Config, *gousb.Interface, *gousb.OutEndpoint, error) {
	configNumber, err := dev.ActiveConfigNum()
	if err != nil {
		return nil, nil, nil, fmt.Errorf("active config: %w", err)
	}
	config, err := dev.Config(configNumber)
	if err != nil {
		return nil, nil, nil, fmt.Errorf("config(%d): %w", configNumber, err)
	}
	if err := dev.SetAutoDetach(true); err != nil {
		config.Close()
		return nil, nil, nil, fmt.Errorf("auto-detach: %w", err)
	}
	iface, err := config.Interface(IfaceNum, AltNum)
	if err != nil {
		config.Close()
		return nil, nil, nil, fmt.Errorf("interface(%d,%d): %w", IfaceNum, AltNum, err)
	}
	var outNumber int
	for _, endpoint := range iface.Setting.Endpoints {
		if endpoint.Direction == gousb.EndpointDirectionOut {
			outNumber = endpoint.Number
			break
		}
	}
	if outNumber == 0 {
		iface.Close()
		config.Close()
		return nil, nil, nil, fmt.Errorf("no OUT endpoint on interface %d", IfaceNum)
	}
	out, err := iface.OutEndpoint(outNumber)
	if err != nil {
		iface.Close()
		config.Close()
		return nil, nil, nil, fmt.Errorf("OUT endpoint %d: %w", outNumber, err)
	}
	return config, iface, out, nil
}

func (d *Device) paceReportLocked() {
	if d.reportDelay > 0 {
		time.Sleep(d.reportDelay)
	}
}

func (d *Device) Close() {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.closed {
		return
	}
	d.closed = true
	if d.handle != nil {
		d.handle.Close()
		d.handle = nil
	}
	if d.cfg != nil {
		d.cfg.Close()
		d.cfg = nil
	}
	if d.dev != nil {
		d.dev.Close()
		d.dev = nil
	}
	if d.ctx != nil {
		d.ctx.Close()
		d.ctx = nil
	}
	d.out = nil
	d.frameValid = false
}

func (d *Device) IsConnected() bool {
	d.mu.Lock()
	defer d.mu.Unlock()
	return !d.closed && d.handle != nil && d.dev != nil && d.out != nil
}
