/* Execute production notify/gate/expiry functions with fake kernel transport. */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>
typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;
#include "../kernel/mechrevo_hotkey_dispatch.h"
#define EC_PROJECT_ID 0x740
#define EC_AP_OEM_BYTE 0x741
#define MCC_EXPECTED_PROJECT_ID 0x1a
#define SCREEN_FLIP_AP_PRESENT_BIT 1
#define SCREEN_FLIP_VALIDATION_SECONDS 5
#define SCREEN_FLIP_PAYLOAD 0xd0
#define MCC_MODE_SWITCH_PAYLOAD_CANDIDATE 0xb0
#define ACPI_TYPE_ANY 0
#define ACPI_TYPE_INTEGER 1
#define ACPI_TYPE_BUFFER 3
#define KEY_F13 183
#define KEY_F19 189
#define KEY_RFKILL 247
#define EV_MSC 4
#define MSC_SCAN 4
#define EC_PRE_FN_KEY 0x98f
#define ACPI_VIDEO_CLASS "video"
#define ACPI_VIDEO_NOTIFY_DEC_BRIGHTNESS 0x87
#define ACPI_VIDEO_NOTIFY_INC_BRIGHTNESS 0x86
#define NOTIFY_DONE 0
struct notifier_block { int unused; };
struct acpi_bus_event { const char *device_class, *bus_id; u32 type; };
#define KEY_ROTATE_DISPLAY 153
#define min_t(type,a,b) ((type)(a)<(type)(b) ? (type)(a) : (type)(b))
union acpi_object {
    u32 type;
    struct { u32 type; u64 value; } integer;
    struct { u32 type; u32 length; u8 *pointer; } buffer;
};
struct work_struct { int unused; };
struct delayed_work { struct work_struct work; };
struct device { void *data; };
struct wmi_device { struct device dev; };
struct acpi_device { struct device dev; };
struct mcc_device {
    int lock;
    struct acpi_device *adev;
    struct delayed_work screen_flip_validation_work;
    bool screen_flip_ap_owned, screen_flip_ready, screen_flip_validation_done;
    bool suspended, removed, screen_flip_last_payload_valid;
    void *screen_flip_input;
    u64 screen_flip_event_count, screen_flip_unexpected_count;
    u64 screen_flip_last_payload, screen_flip_candidate_b0_count;
    struct mcc_hotkey_trace hotkey_trace;
    struct mcc_hotkey_dispatch_state hotkey_dispatch;
};
static struct mcc_device device;
static bool daily_f19;
static bool enable_shared_hotkey_dispatch, screen_flip_as_macro;
static unsigned screen_flip_validation_seconds=5;
static u64 now;
static bool contended;
static int ac_online;
static int power_supply_is_system_supplied(void) { return ac_online; }
static int writes, fail_write, fail_restore, keys, values[4], perf_calls;
static int perf_result;
static enum mcc_hotkey_action perf_action;
static u8 ap, project, pre_fn;
static int scans, last_scan, keycodes[4];
static void *dev_get_drvdata(struct device *dev) { return dev->data; }
static void mutex_lock(int *lock) { assert(!*lock); *lock=1; }
static bool mutex_trylock(int *lock) { if (contended) return false; mutex_lock(lock); return true; }
static void mutex_unlock(int *lock) { assert(*lock); *lock=0; }
static u64 ktime_get_boottime_ns(void) { return now; }
static int mcc_ec_read(struct mcc_device *m, int off, u8 *value) {
    assert(m->lock);
    *value=off==EC_PRE_FN_KEY ? pre_fn : off==EC_PROJECT_ID ? project : ap;
    return 0;
}
static int mcc_ec_update_bits_verified(struct mcc_device *m, int off, u8 mask, u8 value) {
    assert(m->lock && off==EC_AP_OEM_BYTE && mask==1); ++writes;
    if (writes==fail_restore) return -EIO;
    ap=(ap & ~mask) | (value & mask);
    return writes==fail_write ? -EIO : 0;
}
static void input_report_key(void *input, int key, int value) {
    assert(input && keys<4);
    keycodes[keys]=key;
    values[keys++]=value;
}
static void input_event(void *input, int type, int code, int value) {
    assert(input && type==EV_MSC && code==MSC_SCAN);
    scans++; last_scan=value;
}
static void input_sync(void *input) { assert(input); }
static void mcc_hotkey_performance(struct mcc_device *m, struct mcc_hotkey_record *r,
                                  bool permitted, bool busy) {
    assert(m->lock);
    if (!permitted) return;
    if (busy) { r->action=MCC_HOTKEY_PERFORMANCE_BUSY; r->result=-EBUSY; return; }
    ++perf_calls; r->action=perf_action; r->result=perf_result;
    r->before_mode=1; r->target_mode=0;
}
#define to_delayed_work(w) ((struct delayed_work *)(w))
#define container_of(p,type,member) ((void)(p), &device)
#define dev_crit(dev,...) ((void)(dev))
#define dev_warn_ratelimited(dev,...) ((void)(dev))
/* Generated from the current driver, not a second copy of its policy. */
#include "hotkey_notify_under_test.h"
static struct wmi_device wmi;
static void reset(void) {
    memset(&device,0,sizeof(device)); wmi.dev.data=&device;
    device.screen_flip_ready=device.screen_flip_ap_owned=true;
    device.screen_flip_input=&device;
    device.hotkey_dispatch.deadline_ns=6000000000ULL;
    enable_shared_hotkey_dispatch=screen_flip_as_macro=true;
    now=1000000000ULL; ap=0xa5; project=0x1a;
    writes=fail_write=fail_restore=keys=perf_calls=perf_result=0;
    contended=false; perf_action=MCC_HOTKEY_PERFORMANCE_COMMITTED;
    ac_online=1;
}
int main(void) {
    union acpi_object data={.integer={ACPI_TYPE_INTEGER,0xd0}};
    reset(); mcc_screen_flip_notify(&wmi,&data);
    assert(keys==2 && keycodes[0]==KEY_F13 && keycodes[1]==KEY_F13 &&
           values[0]==1 && values[1]==0 && !writes);
    assert(device.hotkey_trace.events[0].action==MCC_HOTKEY_F13_KEY);
    now+=1; mcc_screen_flip_notify(&wmi,&data);
    assert(keys==2 && device.hotkey_trace.events[1].action==MCC_HOTKEY_ROTATION_REPEAT);
    reset(); enable_shared_hotkey_dispatch=false; data.integer.value=0xb0;
    mcc_screen_flip_notify(&wmi,&data);
    assert(!perf_calls && !writes && device.screen_flip_ready);
    assert(device.hotkey_trace.events[0].action==MCC_HOTKEY_PERFORMANCE_BLOCKED);
    reset(); mcc_screen_flip_notify(&wmi,&data);
    assert(perf_calls==1 && !writes && device.screen_flip_ready);
    assert(device.hotkey_trace.events[0].action==MCC_HOTKEY_PERFORMANCE_COMMITTED);
    reset(); ac_online=0; mcc_screen_flip_notify(&wmi,&data);
    assert(!perf_calls && ap==0xa4 && !device.screen_flip_ready);
    assert(device.hotkey_trace.events[0].result==-ENOLINK);
    reset(); contended=true; mcc_screen_flip_notify(&wmi,&data);
    assert(!perf_calls && !device.screen_flip_ready && ap==0xa4);
    assert(device.hotkey_trace.events[0].action==MCC_HOTKEY_PERFORMANCE_BUSY);
    reset(); perf_action=MCC_HOTKEY_PERFORMANCE_FAILED; perf_result=-EIO;
    mcc_screen_flip_notify(&wmi,&data);
    assert(perf_calls==1 && !device.screen_flip_ready && ap==0xa4);
    assert(device.hotkey_trace.events[0].result==-EIO);
    reset(); perf_action=MCC_HOTKEY_PERFORMANCE_REPEAT;
    mcc_screen_flip_notify(&wmi,&data);
    assert(device.screen_flip_ready && !writes);
    reset(); data.integer.value=0x123456789abcdef0ULL;
    mcc_screen_flip_notify(&wmi,&data);
    assert(!keys && !perf_calls && !device.screen_flip_ready && ap==0xa4);
    assert(device.hotkey_trace.unknown==1);
    assert(device.hotkey_trace.events[0].raw_prefix==data.integer.value);
    reset(); u8 bytes[20]={0xd0}; data.buffer.type=ACPI_TYPE_BUFFER;
    data.buffer.pointer=bytes; data.buffer.length=20;
    mcc_screen_flip_notify(&wmi,&data);
    assert(!keys && device.hotkey_trace.malformed==1 && ap==0xa4);
    assert(device.hotkey_trace.events[0].raw_prefix==0xd0);
    reset(); data.integer.type=ACPI_TYPE_INTEGER; data.integer.value=0xd0;
    now=device.hotkey_dispatch.deadline_ns;
    mcc_screen_flip_notify(&wmi,&data);
    assert(!keys && !device.screen_flip_ready && ap==0xa4);
    assert(!device.hotkey_trace.events[0].active);
    reset(); mcc_screen_flip_validation_work(&device.screen_flip_validation_work.work);
    assert(!device.screen_flip_ready && device.screen_flip_validation_done && ap==0xa4);
    mcc_screen_flip_notify(&wmi,&data); assert(!keys);
    /* Acquisition accepted before a transport error still restores our bit. */
    reset(); ap=0xa4; device.screen_flip_ap_owned=false; fail_write=1;
    mutex_lock(&device.lock);
    assert(mcc_screen_flip_gate_enable(&device)==-EIO);
    assert(writes==2 && ap==0xa4 && !device.screen_flip_ap_owned);
    mutex_unlock(&device.lock);
    reset(); mutex_lock(&device.lock);
    assert(mcc_screen_flip_gate_enable(&device)==-EBUSY && !writes);
    mutex_unlock(&device.lock);
    reset(); fail_restore=1; data.integer.value=0xff;
    mcc_screen_flip_notify(&wmi,&data);
    assert(!device.screen_flip_ready && device.screen_flip_ap_owned);
    assert(device.hotkey_dispatch.gate_restore_error==-EIO);
    mcc_screen_flip_validation_work(&device.screen_flip_validation_work.work);
    assert(ap==0xa4 && !device.hotkey_dispatch.gate_restore_error);
    assert(!strcmp(mcc_hotkey_action_name(device.hotkey_trace.events[0].action),"record-only"));
    assert(!strcmp(mcc_hotkey_kind_name(device.hotkey_trace.events[0].kind),"unknown"));
    reset(); data.integer.value=0xa4; mcc_screen_flip_notify(&wmi,&data);
    assert(!keys && !device.screen_flip_ready && device.hotkey_trace.unknown==1);
    reset(); daily_f19=true; enable_shared_hotkey_dispatch=screen_flip_as_macro=false;
    ac_online=0; now=device.hotkey_dispatch.deadline_ns+1;
    data.integer.value=0xc7; mcc_screen_flip_notify(&wmi,&data);
    data.integer.value=0xd0; mcc_screen_flip_notify(&wmi,&data);
    data.integer.value=0xb0; mcc_screen_flip_notify(&wmi,&data);
    assert(keys==2 && values[0]==1 && values[1]==0 && perf_calls==1);
    assert(keycodes[0]==KEY_F19 && keycodes[1]==KEY_F19);
    data.integer.value=0xa4; mcc_screen_flip_notify(&wmi,&data);
    now+=10000000; mcc_screen_flip_notify(&wmi,&data);
    assert(keys==4 && keycodes[2]==KEY_RFKILL && keycodes[3]==KEY_RFKILL &&
           values[2]==1 && values[3]==0);
    assert(device.hotkey_trace.events[4].action==MCC_HOTKEY_RFKILL_REPEAT);
    data.integer.value=0x1a4; mcc_screen_flip_notify(&wmi,&data);
    data.integer.value=0xa5; pre_fn=0; mcc_screen_flip_notify(&wmi,&data);
    assert(!scans);
    pre_fn=0xae; mcc_screen_flip_notify(&wmi,&data);
    assert(scans==1 && last_scan==0xa5);
    data.integer.value=0xb1; pre_fn=0xb2; mcc_screen_flip_notify(&wmi,&data);
    assert(scans==2 && last_scan==0xb1 && keys==4);
    struct acpi_bus_event panel = {"video", "LCD", 0x87};
    assert(mcc_panel_notify(NULL, 0, &panel)==NOTIFY_DONE && scans==2);
    pre_fn=0xb7; mcc_panel_notify(NULL, 0, &panel);
    assert(scans==3 && last_scan==0x87);
    panel.type=0x86; panel.bus_id="HDMI"; pre_fn=0xb8;
    mcc_panel_notify(NULL, 0, &panel);
    assert(scans==3);
    panel.bus_id="EDP1"; mcc_panel_notify(NULL, 0, &panel);
    assert(scans==4 && last_scan==0x86 && keys==4);
    assert(!writes && device.screen_flip_ready);
    /* An unrelated EC operation and a changed last-key latch must not
     * drop an AP-owned brightness request or emit a second desktop key. */
    contended=true; pre_fn=0; data.integer.value=0xb2;
    mcc_screen_flip_notify(&wmi,&data);
    assert(scans==5 && last_scan==0xb2 && keys==4 && !writes);
    contended=false;
    device.screen_flip_ready=false;
    mcc_panel_notify(NULL, 0, &panel);
    mcc_screen_flip_notify(&wmi,&data);
    assert(scans==5);
    data.integer.value=0xa4; mcc_screen_flip_notify(&wmi,&data);
    data.integer.value=0xd0; mcc_screen_flip_notify(&wmi,&data);
    data.integer.value=0xb0; mcc_screen_flip_notify(&wmi,&data);
    assert(keys==4 && perf_calls==1 && device.hotkey_trace.total==10);
    return 0;
}
