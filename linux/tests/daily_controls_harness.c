/* Execute the production transaction header with a fault-injectable EC. */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <limits.h>
#include "../kernel/mechrevo_canglong16x_uapi.h"
#include "daily_test_constants.h"
typedef uint8_t u8;
typedef uint16_t u16;
#define WRITE_ONCE(field, value) ((field) = (value))
static int power_supply_is_system_supplied(void) { return 1; }
#define __user
#define U8_MAX UINT8_MAX
#define ARRAY_SIZE(a) ((int)(sizeof(a) / sizeof((a)[0])))
#define FMODE_WRITE 2
#define CAP_SYS_ADMIN 1
struct mcc_device { bool removed, suspended, daily_blocked, battery_eco_owned; void *owner; int lock; long webcam_next_trigger; };
static long clock_ms;
static long ktime_get_boottime(void) { return clock_ms; }
static bool ktime_before(long a, long b) { return a < b; }
static long ktime_add_ms(long a, long ms) { return a + ms; }
static void msleep(long ms) { clock_ms += ms; }
static bool enable_shared_hotkey_dispatch;
struct mcc_session { struct mcc_device *mdev; };
struct file { struct mcc_session *private_data; int f_mode; };
static bool enable_daily_controls, admin;
static u8 ec[4096];
static int writes, fail_write, fail_restore, alien, input_failure;
static int reads, fail_read, fail_before_write, win_triggers;
static bool trigger_after_failure;
static u8 apply_change;
static bool locked, fn;
static u8 mux_power;
static bool mux_supported;
static int mux_error;
static void mutex_lock(int *lock) { assert(!*lock); *lock = 1; }
static void mutex_unlock(int *lock) { assert(*lock); *lock = 0; }
static bool capable(int cap) { (void)cap; return admin; }
static int copy_from_user(void *dst, const void *src, size_t len) { memcpy(dst, src, len); return 0; }
static const void *memchr_inv(const void *p, int v, size_t len) {
    const u8 *b = p; for (size_t i = 0; i < len; i++) if (b[i] != v) return b+i; return NULL;
}
static int mcc_ec_read(struct mcc_device *m, u16 off, u8 *v) {
    assert(m->lock); if (++reads == fail_read) return -EIO; *v = ec[off]; return 0;
}
static int mcc_ec_write(struct mcc_device *m, u16 off, u8 value) {
    assert(m->lock); ++writes;
    if (writes == fail_before_write) return -EIO;
    if (off == EC_LOGO_MODE && (value & WIN_KEY_TRIGGER_BIT)) ++win_triggers;
    ec[off] = value;
    if (off == EC_LOGO_APPLY) ec[off] ^= apply_change;
    if (off == EC_CUSTOM_STATUS && (value & BIT(4)))
        ec[off] = (value & ~BIT(4)) ^ BIT(3);
    if (writes == fail_write) {
        ec[off] ^= 0x80; /* Later Logo/Custom change must survive recovery. */
        if (trigger_after_failure) ec[EC_LOGO_MODE] |= WIN_KEY_TRIGGER_BIT;
        return -EIO;
    }
    return writes == fail_restore ? -EIO : 0;
}
#include "daily_test_transport.h"
static int mcc_ec_update_bits_verified(struct mcc_device *m, u16 off, u8 mask, u8 value) {
    if (off == EC_LOGO_APPLY)
        return mcc_ec_write_verified(m, off, (ec[off] & ~mask) | (value & mask));
    assert(m->lock); ++writes;
    ec[off] = (ec[off] & ~mask) | (value & mask);
    if (writes == fail_write) {
        /* Simulate unrelated changes between failed apply and restoration. */
        ec[EC_LOGO_MODE] ^= 0x11;
        ec[EC_FAN_RESPECTIVE] ^= 0x80;
        if (alien) ec[off] = (ec[off] & ~mask) | (9 & mask);
        return -EIO; /* EC may have accepted a write despite transport error. */
    }
    return writes == fail_restore ? -EIO : 0;
}
static u8 mcc_logo_color_raw(u8 color) { return color * 10 / 51; }
static int mcc_read_input_key_state(struct mcc_device *m, u8 sel, bool *v) {
    assert(m->lock); *v = sel ? fn : locked; return 0;
}
static int mcc_set_input_key_state(struct mcc_device *m, u8 sel, bool v) {
    assert(m->lock); ++writes; if (sel) fn = v; else locked = v;
    return writes <= input_failure ? -EIO : 0;
}
/* The performance transaction itself is exercised in its dedicated harness. */
static int mcc_daily_performance(struct mcc_device *m, const struct mcc_daily_performance_request *r) {
    assert(m->lock); (void)r; return 0;
}
static int mcc_read_igpu_eco_state(struct mcc_device *m, struct mcc_igpu_eco_state *s) {
    assert(m->lock); memset(s, 0, sizeof(*s)); s->supported = mux_supported; s->dgpu_power_raw = mux_power; return 0;
}
static int mcc_set_igpu_eco(struct mcc_device *m, bool enabled) {
    assert(m->lock && !enabled); ++writes; mux_power = 0xaa; return mux_error;
}
static int mcc_restore_default_fan(struct mcc_device *m) { assert(m->lock); return 0; }
#include "../kernel/mechrevo_daily_controls.h"
static struct mcc_device device;
static struct mcc_session session = { &device };
static struct file fd = { &session, FMODE_WRITE };
static void reset(void) {
    memset(&device, 0, sizeof(device)); memset(ec, 0, sizeof(ec));
    ec[EC_PROJECT_ID] = MCC_EXPECTED_PROJECT_ID;
    ec[EC_LOGO_CONTROL] = 0x61; ec[EC_LOGO_MODE] = 0x11;
    ec[EC_FAN_RESPECTIVE] = 0x80; ec[EC_LOGO_RED] = 10;
    ec[EC_LOGO_GREEN] = 20; ec[EC_LOGO_BLUE] = 30;
    writes = fail_write = fail_restore = alien = input_failure = 0;
    apply_change = 0;
    reads = fail_read = fail_before_write = win_triggers = 0; trigger_after_failure = false;
    locked = fn = enable_shared_hotkey_dispatch = false;
    mux_power = 0xaa; mux_supported = true; mux_error = 0;
    enable_daily_controls = admin = true; fd.f_mode = FMODE_WRITE;
}
static struct mcc_daily_logo_request logo(void) {
    struct mcc_daily_logo_request r = {0};
    r.target.api_version = MCC_API_VERSION; r.target.enabled = 1;
    r.target.effect = MCC_LOGO_SINGLE; r.target.brightness = 4;
    r.target.red = 255; r.target.green = 51; r.target.blue = 102;
    r.expected_brightness = 3; r.expected_red_raw = 10;
    r.expected_green_raw = 20; r.expected_blue_raw = 30;
    return r;
}
static int input(struct mcc_daily_input_request *r) { return mcc_daily_ioctl(&fd, MCC_IOC_SET_DAILY_INPUT, r); }
static int light(struct mcc_daily_logo_request *r) { return mcc_daily_ioctl(&fd, MCC_IOC_SET_DAILY_LOGO, r); }
static int power(struct mcc_daily_power_request *r) { return mcc_daily_ioctl(&fd, MCC_IOC_SET_DAILY_POWER, r); }
static void power_tests(void) {
    struct mcc_daily_power_request r={MCC_API_VERSION,0,0,1,0};
    for (int sel=0; sel<=1; sel++) {
        u16 off=sel ? EC_CUSTOM_COMMAND : EC_LOGO_MODE;
        u8 mask=sel ? AC_RECOVERY_BIT : USB_CHARGER_BIT;
        r.selector=sel;
        for (int byte=0; byte<=255; byte++) for (int target=0; target<=1; target++) {
            reset(); ec[off]=byte; r.expected=!!(byte & mask); r.value=target;
            int result=power(&r);
            if (!sel && (byte & WIN_KEY_TRIGGER_BIT) && r.expected!=target) {
                assert(result==-EBUSY && !writes && ec[off]==byte);
            } else {
                assert(!result && ec[off]==((byte & ~mask) | (target ? mask : 0)));
                assert(writes==(r.expected!=target) && !device.owner);
            }
            assert(!win_triggers && !device.daily_blocked);
        }
        r.expected=0; r.value=1;
        reset(); ec[off]=mask; assert(power(&r)==-EAGAIN && !writes);
        reset(); ec[off]=0; fail_before_write=1;
        assert(power(&r)==-EIO && writes==1 && !ec[off] && !device.daily_blocked);
        reset(); ec[off]=0; fail_write=1;
        assert(power(&r)==-EIO && writes==2 && ec[off]==0x80 && !device.daily_blocked && !win_triggers);
        reset(); ec[off]=0; fail_write=1; fail_restore=2;
        assert(power(&r)==-EUCLEAN && device.daily_blocked);
        int saved=writes; assert(power(&r)==-EUCLEAN && writes==saved);
        reset(); ec[off]=0; fail_read=2;
        assert(power(&r)==-EIO && !writes);
        reset(); ec[off]=0; fail_read=3; /* Apply verification read fails once. */
        assert(power(&r)==-EIO && writes==2 && !ec[off] && !device.daily_blocked);
        reset(); ec[off]=0; fail_write=1; fail_read=3; /* Recovery cannot read. */
        assert(power(&r)==-EUCLEAN && device.daily_blocked && writes==1);
        reset(); ec[off]=0; enable_daily_controls=false; assert(power(&r)==-EROFS && !writes);
        reset(); ec[off]=0; admin=false; assert(power(&r)==-EPERM && !writes);
        reset(); ec[off]=0; fd.f_mode=0; assert(power(&r)==-EBADF && !writes);
        reset(); ec[off]=0; device.owner=&session; assert(power(&r)==-EBUSY && !writes);
        reset(); ec[off]=0; ec[EC_PROJECT_ID]=0; assert(power(&r)==-EKEYREJECTED && !writes);
    }
    r.selector=0; r.expected=0; r.value=1;
    reset(); ec[EC_LOGO_MODE]=0; fail_write=1; trigger_after_failure=true;
    assert(power(&r)==-EUCLEAN && device.daily_blocked && writes==1 && !win_triggers);
    assert(ec[EC_LOGO_MODE]==(0x80|USB_CHARGER_BIT|WIN_KEY_TRIGGER_BIT));
    reset(); r.api_version=0; assert(power(&r)==-EPROTO && !writes); r.api_version=MCC_API_VERSION;
    reset(); r.selector=2; assert(power(&r)==-EINVAL && !writes); r.selector=0;
    reset(); r.expected=2; assert(power(&r)==-EINVAL && !writes); r.expected=0;
    reset(); r.value=2; assert(power(&r)==-EINVAL && !writes); r.value=1;
    reset(); r.reserved=1; assert(power(&r)==-EINVAL && !writes);
    puts("PASS: production power transactions/transport, 1024 shared-byte cases, Win-trigger exclusion, faults and gates");
}
int main(void) {
    struct mcc_mux_wake_request w = {MCC_API_VERSION, 0xaa, {0}};
    reset(); assert(mcc_daily_ioctl(&fd, MCC_IOC_MUX_WAKE_DGPU, &w) == 0 && writes == 1 && !device.owner);
    assert(mcc_daily_ioctl(&fd, MCC_IOC_MUX_WAKE_DGPU, &w) == 0 && writes == 2); /* Upstream repeats OFF. */
    reset(); mux_power = 0x55; assert(mcc_daily_ioctl(&fd, MCC_IOC_MUX_WAKE_DGPU, &w) == -EAGAIN && !writes);
    w.expected_power_raw = 0x55;
    assert(mcc_daily_ioctl(&fd, MCC_IOC_MUX_WAKE_DGPU, &w) == 0 && mux_power == 0xaa && writes == 1);
    reset(); w.expected_power_raw = 1; assert(mcc_daily_ioctl(&fd, MCC_IOC_MUX_WAKE_DGPU, &w) == -EINVAL && !writes);
    w.expected_power_raw = 0xaa;
    reset(); mux_supported = false; assert(mcc_daily_ioctl(&fd, MCC_IOC_MUX_WAKE_DGPU, &w) == -EOPNOTSUPP && !writes);
    reset(); admin = false; assert(mcc_daily_ioctl(&fd, MCC_IOC_MUX_WAKE_DGPU, &w) == -EPERM && !writes);
    reset(); enable_daily_controls = false; assert(mcc_daily_ioctl(&fd, MCC_IOC_MUX_WAKE_DGPU, &w) == -EROFS && !writes);
    reset(); device.owner = &session; assert(mcc_daily_ioctl(&fd, MCC_IOC_MUX_WAKE_DGPU, &w) == -EBUSY && !writes);
    reset(); ec[EC_PROJECT_ID] = 0; assert(mcc_daily_ioctl(&fd, MCC_IOC_MUX_WAKE_DGPU, &w) == -EKEYREJECTED && !writes);
    reset(); mux_error = -EIO; assert(mcc_daily_ioctl(&fd, MCC_IOC_MUX_WAKE_DGPU, &w) == -EUCLEAN && device.daily_blocked && writes == 1);
    assert(mcc_daily_ioctl(&fd, MCC_IOC_MUX_WAKE_DGPU, &w) == -EUCLEAN && writes == 1); /* Never power off to undo. */
    struct mcc_daily_input_request r = {MCC_API_VERSION, MCC_INPUT_WIN_KEY_LOCKED, 0, 1, 0};
    reset(); enable_daily_controls = false; assert(input(&r) == -EROFS && !writes);
    reset(); admin = false; assert(input(&r) == -EPERM && !writes);
    reset(); fd.f_mode = 0; assert(input(&r) == -EBADF && !writes);
    reset(); ec[EC_PROJECT_ID] = 0; assert(input(&r) == -EKEYREJECTED && !writes);
    reset(); device.owner = &session; assert(input(&r) == -EBUSY && !writes);
    reset(); enable_shared_hotkey_dispatch = true; assert(input(&r) == -EBUSY && !writes);
    reset(); device.removed = true; assert(input(&r) == -ENODEV && !writes);
    reset(); device.suspended = true; assert(input(&r) == -EHOSTDOWN && !writes);
    reset(); r.selector = 2; assert(input(&r) == -EINVAL && !writes); r.selector = 0;
    reset(); locked = true; assert(input(&r) == -EAGAIN && !writes);
    reset(); assert(input(&r) == 0 && locked && writes == 1 && !device.owner);
    r.expected = 1; assert(input(&r) == 0 && locked && writes == 1); r.expected = 0;
    reset(); input_failure = 1; assert(input(&r) == -EIO && !locked && writes == 2 && !device.daily_blocked);
    reset(); input_failure = 2; assert(input(&r) == -EUCLEAN && device.daily_blocked);
    assert(input(&r) == -EUCLEAN && writes == 2);
    reset(); r.selector = 1; assert(input(&r) == 0 && fn && !locked); r.selector = 0;
    struct mcc_daily_logo_request l = logo();
    reset(); apply_change = LOGO_APPLY_BIT;
    assert(light(&l) == 0 && !device.owner && writes == 5 && !ec[EC_LOGO_APPLY]);
    assert(ec[EC_LOGO_RED] == 50 && ec[EC_LOGO_GREEN] == 10 && ec[EC_LOGO_BLUE] == 20);
    assert(ec[EC_LOGO_CONTROL] == 0x81 && ec[EC_LOGO_MODE] == 0x11 && ec[EC_FAN_RESPECTIVE] == 0x80);
    l.expected_red_raw = 50; l.expected_green_raw = 10; l.expected_blue_raw = 20; l.expected_brightness = 4;
    assert(light(&l) == 0 && writes == 6 && !ec[EC_LOGO_APPLY]);
    apply_change |= BIT(5);
    assert(light(&l) == -EUCLEAN && device.daily_blocked);
    l = logo();
    reset(); l.expected_red_raw++; assert(light(&l) == -EAGAIN && !writes); l = logo();
    reset(); ec[EC_LOGO_CONTROL] &= ~LOGO_SUPPORT_BIT; assert(light(&l) == -EOPNOTSUPP && !writes);
    reset(); l.target.red = l.target.green = l.target.blue = 1; assert(light(&l) == -EINVAL && !writes); l = logo();
    reset(); l.target.reserved = 1; assert(light(&l) == -EINVAL && !writes); l = logo();
    reset(); l.target.enabled = 0; assert(light(&l) == -EINVAL && !writes);
    memset(&l.target.enabled, 0, sizeof(l.target) - 4);
    assert(light(&l) == 0 && writes == 2 && ec[EC_LOGO_CONTROL] == 1 && ec[EC_LOGO_RED] == 10);
    l = logo(); reset(); l.target.effect = MCC_LOGO_BREATHING;
    l.target.red = l.target.green = l.target.blue = 0; l.target.breathing_color = 7;
    assert(light(&l) == 0 && writes == 3 && ec[EC_FAN_RESPECTIVE] == 0x87 && ec[EC_LOGO_RED] == 10);
    reset(); l.target.effect = MCC_LOGO_MIX; l.target.breathing_color = 0;
    assert(light(&l) == -EBUSY && !writes);
    ec[EC_LOGO_MODE] &= ~WIN_KEY_TRIGGER_BIT;
    assert(light(&l) == 0 && (ec[EC_LOGO_MODE] & LOGO_MIX_BIT));
    l = logo(); reset(); fail_write = 2;
    assert(light(&l) == -EIO && !device.daily_blocked);
    assert(ec[EC_LOGO_RED] == 10 && ec[EC_LOGO_GREEN] == 20 && ec[EC_LOGO_BLUE] == 30);
    assert(ec[EC_LOGO_MODE] == 0 && ec[EC_FAN_RESPECTIVE] == 0); /* unrelated changes retained */
    reset(); fail_write = 2; fail_restore = 3;
    assert(light(&l) == -EUCLEAN && device.daily_blocked);
    int saved_writes = writes; assert(light(&l) == -EUCLEAN && writes == saved_writes);
    reset(); fail_write = 2; alien = 1;
    assert(light(&l) == -EUCLEAN && device.daily_blocked && ec[EC_LOGO_GREEN] == 9);
    puts("PASS: daily gates, stale-state exclusion, persistence, masks and failure restoration");
    power_tests();
    reset();
    ec[EC_CUSTOM_STATUS] = 0x40;
    struct mcc_daily_input_request cam = { MCC_API_VERSION, 0, 1, 0, 0 };
    assert(!mcc_daily_ioctl(&fd, MCC_IOC_SET_WEBCAM, &cam));
    assert(ec[EC_CUSTOM_STATUS] == 0x48 && writes == 1);
    cam.expected = 0;
    assert(!mcc_daily_ioctl(&fd, MCC_IOC_SET_WEBCAM, &cam) && writes == 1);
    cam.value = 1;
    assert(mcc_daily_ioctl(&fd, MCC_IOC_SET_WEBCAM, &cam) == -EBUSY && writes == 1);
    clock_ms += 15000;
    assert(!mcc_daily_ioctl(&fd, MCC_IOC_SET_WEBCAM, &cam));
    assert(ec[EC_CUSTOM_STATUS] == 0x40 && writes == 2);
    return 0;
}
