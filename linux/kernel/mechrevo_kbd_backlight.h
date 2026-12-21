/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Standard keyboard LED, backed by the user session's existing USB owner.
 * /dev/mechrevo-kbd-backlight exchanges one pair of little-endian u32s.
 * Reads deliver the latest target. Writes acknowledge a request with the
 * verified level (U32_MAX on failure), or publish an independent HID reading
 * with sequence 0. There is no EC, HID or arbitrary command interface here.
 */
struct mcc_kbd_message {
	__le32 sequence;
	__le32 level;
};

static enum led_brightness mcc_kbd_get(struct led_classdev *led)
{
	struct mcc_kbd *kbd = container_of(led, struct mcc_kbd, led);

	guard(spinlock_irqsave)(&kbd->lock);
	/* Relative writes must accumulate even before the USB round trip. */
	return kbd->queued || kbd->delivered ? kbd->requested : kbd->confirmed;
}

static void mcc_kbd_set(struct led_classdev *led, enum led_brightness level)
{
	struct mcc_kbd *kbd = container_of(led, struct mcc_kbd, led);

	scoped_guard(spinlock_irqsave, &kbd->lock) {
		if (!kbd->ready || kbd->dead)
			return;
		if (!++kbd->sequence)
			++kbd->sequence;
		kbd->requested = level;
		kbd->queued = true;
	}
	wake_up_interruptible(&kbd->wait);
}

static int mcc_kbd_open(struct inode *inode, struct file *file)
{
	struct miscdevice *misc = file->private_data;
	struct mcc_device *mdev = container_of(misc, struct mcc_device, kbd.misc);

	if ((file->f_flags & O_ACCMODE) != O_RDWR)
		return -EACCES;
	guard(mutex)(&mdev->lock);
	if (mdev->removed)
		return -ENODEV;
	if (mdev->kbd.opened)
		return -EBUSY;
	mdev->kbd.opened = true;
	kref_get(&mdev->refcount);
	file->private_data = mdev;
	return stream_open(inode, file);
}

static int mcc_kbd_release(struct inode *inode, struct file *file)
{
	struct mcc_device *mdev = file->private_data;
	struct mcc_kbd *kbd = &mdev->kbd;

	scoped_guard(mutex, &mdev->lock) {
		kbd->opened = false;
		if (mdev->removed)
			break;
		guard(mutex)(&kbd->led.led_access);
		led_sysfs_disable(&kbd->led);
		guard(spinlock_irqsave)(&kbd->lock);
		kbd->ready = false;
		kbd->queued = false;
		kbd->delivered = 0;
	}
	kref_put(&mdev->refcount, mcc_device_release);
	return 0;
}

static __poll_t mcc_kbd_poll(struct file *file, poll_table *wait)
{
	struct mcc_device *mdev = file->private_data;
	struct mcc_kbd *kbd = &mdev->kbd;

	poll_wait(file, &kbd->wait, wait);
	guard(spinlock_irqsave)(&kbd->lock);
	if (kbd->dead)
		return EPOLLHUP | EPOLLERR;
	return kbd->queued ? EPOLLIN | EPOLLRDNORM : 0;
}

static ssize_t mcc_kbd_read(struct file *file, char __user *buf,
			    size_t count, loff_t *pos)
{
	struct mcc_device *mdev = file->private_data;
	struct mcc_kbd *kbd = &mdev->kbd;
	struct mcc_kbd_message msg;
	int ret;

	if (count < sizeof(msg))
		return -EINVAL;
	if (!(file->f_flags & O_NONBLOCK)) {
		ret = wait_event_interruptible(kbd->wait, mcc_kbd_poll(file, NULL));
		if (ret)
			return ret;
	}
	scoped_guard(spinlock_irqsave, &kbd->lock) {
		if (kbd->dead)
			return -ENODEV;
		if (!kbd->queued)
			return -EAGAIN;
		kbd->queued = false;
		kbd->delivered = kbd->sequence;
		msg.sequence = cpu_to_le32(kbd->sequence);
		msg.level = cpu_to_le32(kbd->requested);
	}
	return copy_to_user(buf, &msg, sizeof(msg)) ? -EFAULT : sizeof(msg);
}

static ssize_t mcc_kbd_write(struct file *file, const char __user *buf,
			     size_t count, loff_t *pos)
{
	struct mcc_device *mdev = file->private_data;
	struct mcc_kbd *kbd = &mdev->kbd;
	struct mcc_kbd_message msg;
	u32 seq, level;
	bool notify;

	if (count != sizeof(msg))
		return -EINVAL;
	if (copy_from_user(&msg, buf, sizeof(msg)))
		return -EFAULT;
	seq = le32_to_cpu(msg.sequence);
	level = le32_to_cpu(msg.level);
	if (level > kbd->led.max_brightness && !(seq && level == U32_MAX))
		return -ERANGE;

	guard(mutex)(&mdev->lock);
	if (mdev->removed)
		return -ENODEV;
	guard(mutex)(&kbd->led.led_access);
	scoped_guard(spinlock_irqsave, &kbd->lock) {
		if (seq && seq != kbd->delivered)
			return -ESTALE;
		if (seq)
			kbd->delivered = 0;
		/* Ordinary sysfs writes already have a desktop source. Report
		 * only out-of-band changes and corrections, never an echo.
		 */
		notify = !kbd->queued && !kbd->delivered &&
			 (seq ? level != kbd->requested : level != kbd->confirmed);
		if (level != U32_MAX)
			kbd->confirmed = level;
		level = kbd->confirmed;
		kbd->ready = true;
	}
	led_sysfs_enable(&kbd->led);
	if (notify)
		led_classdev_notify_brightness_hw_changed(&kbd->led, level);
	return sizeof(msg);
}

static const struct file_operations mcc_kbd_fops = {
	.owner = THIS_MODULE,
	.open = mcc_kbd_open,
	.release = mcc_kbd_release,
	.read = mcc_kbd_read,
	.poll = mcc_kbd_poll,
	.write = mcc_kbd_write,
};

static int mcc_kbd_register(struct mcc_device *mdev, struct device *dev)
{
	struct mcc_kbd *kbd = &mdev->kbd;
	int ret;

	spin_lock_init(&kbd->lock);
	init_waitqueue_head(&kbd->wait);
	kbd->led.name = "mechrevo::kbd_backlight";
	kbd->led.max_brightness = 100;
	kbd->led.brightness_get = mcc_kbd_get;
	kbd->led.brightness_set = mcc_kbd_set;
	/* Expose the LED at probe for desktop discovery. Reject sysfs writes
	 * until keyboardd supplies its initial read-back, including at boot.
	 */
	kbd->led.flags = LED_SYSFS_DISABLE | LED_BRIGHT_HW_CHANGED |
			 LED_RETAIN_AT_SHUTDOWN | LED_REJECT_NAME_CONFLICT;
	ret = led_classdev_register(dev, &kbd->led);
	if (ret)
		return ret;
	kbd->misc.minor = MISC_DYNAMIC_MINOR;
	kbd->misc.name = "mechrevo-kbd-backlight";
	kbd->misc.fops = &mcc_kbd_fops;
	kbd->misc.parent = dev;
	kbd->misc.mode = 0600;
	ret = misc_register(&kbd->misc);
	if (ret) {
		led_classdev_unregister(&kbd->led);
		return ret;
	}
	kbd->registered = true;
	return 0;
}

static void mcc_kbd_unregister(struct mcc_device *mdev)
{
	struct mcc_kbd *kbd = &mdev->kbd;

	if (!kbd->registered)
		return;
	misc_deregister(&kbd->misc);
	scoped_guard(spinlock_irqsave, &kbd->lock)
		kbd->dead = true;
	wake_up_interruptible(&kbd->wait);
	led_classdev_unregister(&kbd->led);
}
