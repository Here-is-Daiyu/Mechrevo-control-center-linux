// SPDX-License-Identifier: GPL-2.0
/*
 * Read-only probe for the CANGLONG screen-rotation WMI hotkey.
 *
 * The WMI core evaluates _WED before invoking this callback. This module only
 * logs the returned object; it does not write EC/WMI state, register an input
 * device, or rotate a display.
 */

#include <linux/acpi.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/wmi.h>

#define SCREEN_FLIP_GUID "ABBC0F72-8EA1-11D1-00A0-C90629100000"
#define SCREEN_FLIP_NOTIFY_ID 0xd2

static void screen_flip_notify(struct wmi_device *wdev,
			       union acpi_object *data)
{
	u32 preview_length;

	if (!data) {
		dev_info(&wdev->dev, "event=0x%02x payload=none\n",
			 SCREEN_FLIP_NOTIFY_ID);
		return;
	}

	switch (data->type) {
	case ACPI_TYPE_INTEGER:
		dev_info(&wdev->dev,
			 "event=0x%02x payload_type=integer value=0x%llx\n",
			 SCREEN_FLIP_NOTIFY_ID,
			 (unsigned long long)data->integer.value);
		break;
	case ACPI_TYPE_BUFFER:
		preview_length = min_t(u32, data->buffer.length, 16);
		dev_info(&wdev->dev,
			 "event=0x%02x payload_type=buffer length=%u first16=%*ph\n",
			 SCREEN_FLIP_NOTIFY_ID, data->buffer.length,
			 preview_length, data->buffer.pointer);
		break;
	default:
		dev_info(&wdev->dev, "event=0x%02x payload_type=%u\n",
			 SCREEN_FLIP_NOTIFY_ID, data->type);
		break;
	}
}

static int screen_flip_probe(struct wmi_device *wdev, const void *context)
{
	dev_info(&wdev->dev, "bound read-only notify_id=0x%02x\n",
		 SCREEN_FLIP_NOTIFY_ID);
	return 0;
}

static const struct wmi_device_id screen_flip_id_table[] = {
	{ SCREEN_FLIP_GUID, NULL },
	{ }
};
MODULE_DEVICE_TABLE(wmi, screen_flip_id_table);

static struct wmi_driver screen_flip_driver = {
	.driver = {
		.name = "mechrevo_screen_flip_probe",
	},
	.id_table = screen_flip_id_table,
	.probe = screen_flip_probe,
	.notify = screen_flip_notify,
};
module_wmi_driver(screen_flip_driver);

MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("Read-only Mechrevo screen-rotation WMI hotkey probe");
