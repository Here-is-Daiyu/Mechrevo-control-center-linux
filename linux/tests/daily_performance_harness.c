/* Execute production committed performance transactions with a fake EC. */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <limits.h>
#include "../kernel/mechrevo_canglong16x_uapi.h"
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
#define BIT(n) (1U << (n))
#define U8_MAX UINT8_MAX
#include "performance_test_constants.h"
#include "../kernel/mechrevo_hotkey_dispatch.h"
struct mcc_device {
    bool daily_blocked;
    void *owner;
    struct mcc_hotkey_dispatch_state hotkey_dispatch;
};
static u8 ec[4096], original[4096];
static int writes, fail_write, fail_restore, alien_at, reads, fail_read;
static int corrupt_table_at, ram_enable_writes;
static int mcc_ec_read(struct mcc_device *m, u16 offset, u8 *value) {
    (void)m; assert(offset < sizeof(ec));
    if (++reads == fail_read) return -EIO;
    *value = ec[offset]; return 0;
}
static int mcc_ec_update_bits_verified(struct mcc_device *m, u16 off, u8 mask, u8 value) {
    (void)m; assert(off < sizeof(ec)); ++writes;
    ec[off] = (ec[off] & ~mask) | (value & mask);
    if (off == EC_RAM_FAN_CONTROL && (value & RAM_FAN_CONTROL_BIT))
        ++ram_enable_writes;
    if (writes == corrupt_table_at)
        ec[EC_CPU_UP_BASE] = original[EC_CPU_UP_BASE];
    if (off == EC_FAN_MODE) ec[off] |= FAN_MODE_PHYSICAL_KEY_AUX_BIT;
    if (writes == alien_at) {
        ec[EC_FAN_MODE] = FAN_MODE_OFFICE;
        ec[EC_CUSTOM_STATUS] &= ~CUSTOM_STATUS_BIT;
        ec[EC_CPU_UP_BASE] = 93; /* physical mode's own table */
        return -EIO;
    }
    if (writes == fail_write) {
        ec[EC_FAN_RESPECTIVE] ^= 3; /* unrelated Logo color must survive */
        ec[EC_CUSTOM_COMMAND] ^= 8; /* unrelated AC recovery bit */
        return -EIO; /* write was accepted before transport error */
    }
    return writes == fail_restore ? -EIO : 0;
}
static int mcc_fixed_mode_value(u8 mode, u8 *value) {
    switch (mode) {
    case MCC_MODE_OFFICE: *value=FAN_MODE_OFFICE; return 0;
    case MCC_MODE_BALANCED: *value=FAN_MODE_BALANCED; return 0;
    case MCC_MODE_TURBO: *value=FAN_MODE_TURBO; return 0;
    default: return -EINVAL;
    }
}
static int mcc_wait_mode_state(struct mcc_device *m, u8 mode, bool boost) {
    (void)m;
    return mcc_decode_mode(ec[EC_FAN_MODE], ec[EC_CUSTOM_STATUS]) == mode &&
        !!(ec[EC_FAN_MODE] & FAN_BOOST_BIT) == boost ? 0 : -EIO;
}
#include "../kernel/mechrevo_daily_performance.h"
static struct mcc_device device;
static void reset(u8 mode, bool boost) {
    memset(&device,0,sizeof(device));
    for (unsigned i=0; i<sizeof(ec); i++) ec[i]=(i*17+11)%253;
    u8 command; assert(!mcc_fixed_mode_value(mode == MCC_MODE_CUSTOM ? MCC_MODE_BALANCED : mode,&command));
    ec[EC_FAN_MODE]=command | (boost ? FAN_BOOST_BIT : 0) | 0x20;
    ec[EC_CUSTOM_STATUS]=(ec[EC_CUSTOM_STATUS] & ~CUSTOM_STATUS_BIT) | (mode == MCC_MODE_CUSTOM ? CUSTOM_STATUS_BIT : 0);
    ec[EC_CUSTOM_COMMAND]=(ec[EC_CUSTOM_COMMAND] & ~CUSTOM_COMMAND_BIT) | (mode == MCC_MODE_CUSTOM ? CUSTOM_COMMAND_BIT : 0);
    ec[EC_RAM_FAN_CONTROL]|=RAM_FAN_CONTROL_BIT;
    memcpy(original,ec,sizeof(ec));
    writes=fail_write=fail_restore=alien_at=reads=fail_read=0;
    corrupt_table_at=ram_enable_writes=0;
}
static void restored(void) {
    for (unsigned i=0; i<sizeof(ec); i++) {
        u8 mask=255;
        if (i==EC_FAN_MODE) mask &= ~FAN_MODE_PHYSICAL_KEY_AUX_BIT;
        if (i==EC_FAN_RESPECTIVE) mask &= ~3;
        if (i==EC_CUSTOM_COMMAND) mask &= ~8;
        assert(!((ec[i]^original[i]) & mask));
    }
    assert(!device.daily_blocked);
}
int main(void) {
    int total;
    struct mcc_daily_performance_request r={MCC_API_VERSION,0,MCC_MODE_TURBO,MCC_MODE_BALANCED,1};
    reset(MCC_MODE_BALANCED,true);
    r.expected_mode=MCC_MODE_OFFICE;
    assert(mcc_daily_performance(&device,&r)==-EAGAIN && !writes);
    r.expected_mode=MCC_MODE_BALANCED;
    ec[EC_FAN_MODE]=FAN_MODE_STATUS_MASK;
    assert(mcc_daily_performance(&device,&r)==-EPROTO && !writes);
    reset(MCC_MODE_BALANCED,true);
    assert(!mcc_daily_performance(&device,&r)); total=writes;
    assert(!mcc_wait_mode_state(&device,MCC_MODE_TURBO,false));
    assert(ec[EC_GPU_CTGP_DELTA]==50 && ec[EC_CPU_SPL]==0);
    assert((ec[EC_FAN_RESPECTIVE]&127)==(original[EC_FAN_RESPECTIVE]&127));
    assert(ec[0x7ab]==original[0x7ab] && ec[0x7a6]==original[0x7a6]);
    reset(MCC_MODE_BALANCED,true); corrupt_table_at=98;
    assert(mcc_daily_performance(&device,&r)==-EIO); restored();
    assert(ram_enable_writes==1); /* Only the completed rollback enables RAM. */
    for (int i=1;i<=total;i++) {
        reset(MCC_MODE_BALANCED,true); fail_write=i;
        assert(mcc_daily_performance(&device,&r)==-EIO); restored();
        assert((ec[EC_FAN_RESPECTIVE]&3)==((original[EC_FAN_RESPECTIVE]^3)&3));
        assert((ec[EC_CUSTOM_COMMAND]&8)==((original[EC_CUSTOM_COMMAND]^8)&8));
    }
    for (int mode=0;mode<=MCC_MODE_CUSTOM;mode++) {
        reset(mode,true); r.expected_mode=mode; r.value=MCC_MODE_OFFICE;
        assert(!mcc_daily_performance(&device,&r));
        assert(ec[EC_GPU_CTGP_DELTA]==0 && !mcc_wait_mode_state(&device,MCC_MODE_OFFICE,false));
        reset(mode,true); fail_write=2;
        assert(mcc_daily_performance(&device,&r)==-EIO); restored();
    }
    r.expected_mode=MCC_MODE_BALANCED; r.value=MCC_MODE_TURBO;
    reset(MCC_MODE_BALANCED,true); alien_at=10;
    assert(mcc_daily_performance(&device,&r)==-EUCLEAN && device.daily_blocked);
    assert(ec[EC_FAN_MODE]==FAN_MODE_OFFICE && ec[EC_CPU_UP_BASE]==93);
    /* A physical key during rollback ends restoration before another write. */
    reset(MCC_MODE_BALANCED,true); fail_write=total; alien_at=total+3;
    assert(mcc_daily_performance(&device,&r)==-EUCLEAN && device.daily_blocked);
    assert(writes==alien_at && ec[EC_FAN_MODE]==FAN_MODE_OFFICE && ec[EC_CPU_UP_BASE]==93);
    reset(MCC_MODE_BALANCED,true); fail_write=10; fail_restore=11;
    assert(mcc_daily_performance(&device,&r)==-EUCLEAN && device.daily_blocked);
    assert(!(ec[EC_RAM_FAN_CONTROL]&RAM_FAN_CONTROL_BIT));
    reset(MCC_MODE_BALANCED,true); fail_read=10;
    assert(mcc_daily_performance(&device,&r)==-EIO && !writes);
    r.selector=1; r.value=0;
    for (int mode=0;mode<=MCC_MODE_CUSTOM;mode++) {
        reset(mode,true); r.expected_mode=mode;
        assert(!mcc_daily_performance(&device,&r) && writes==2);
        assert(!mcc_wait_mode_state(&device,mode,false));
        for (int i=1;i<=2;i++) {
            reset(mode,true); fail_write=i;
            assert(mcc_daily_performance(&device,&r)==-EIO); restored();
        }
    }
    /* Execute the actual B0 adapter and the actual daily transaction together.
     * Disabled, expired, contended, leased and unknown states never write.
     */
    struct mcc_hotkey_record event;
    for (int mode=0;mode<=MCC_MODE_TURBO;mode++) {
        reset(mode,false);
        device.hotkey_dispatch.deadline_ns=10000000000ULL;
        event=(struct mcc_hotkey_record){.boottime_ns=1000000000ULL,
            .active=true,.action=MCC_HOTKEY_PERFORMANCE_BLOCKED,
            .before_mode=MCC_HOTKEY_NO_MODE,.target_mode=MCC_HOTKEY_NO_MODE};
        mcc_hotkey_performance(&device,&event,false,false);
        assert(!writes && event.action==MCC_HOTKEY_PERFORMANCE_BLOCKED);
        mcc_hotkey_performance(&device,&event,true,true);
        assert(!writes && event.action==MCC_HOTKEY_PERFORMANCE_BUSY && event.result==-EBUSY);
        device.owner=&device;
        mcc_hotkey_performance(&device,&event,true,false);
        assert(!writes && event.action==MCC_HOTKEY_PERFORMANCE_BUSY);
        device.owner=NULL; event.result=0;
        mcc_hotkey_performance(&device,&event,true,false);
        int expected=mode==MCC_MODE_BALANCED ? MCC_MODE_OFFICE :
            mode==MCC_MODE_OFFICE ? MCC_MODE_TURBO : MCC_MODE_BALANCED;
        assert(event.action==MCC_HOTKEY_PERFORMANCE_COMMITTED && !event.result);
        assert(event.before_mode==(u32)mode && event.target_mode==(u32)expected);
        assert(!mcc_wait_mode_state(&device,expected,false));
        int committed_writes=writes;
        event.boottime_ns+=MCC_HOTKEY_REPEAT_NS-1;
        mcc_hotkey_performance(&device,&event,true,false);
        assert(writes==committed_writes && event.action==MCC_HOTKEY_PERFORMANCE_REPEAT);
        event.boottime_ns=0; /* delayed/out-of-order callback */
        mcc_hotkey_performance(&device,&event,true,false);
        assert(writes==committed_writes && event.action==MCC_HOTKEY_PERFORMANCE_REPEAT);
        event.boottime_ns=device.hotkey_dispatch.deadline_ns;
        mcc_hotkey_performance(&device,&event,true,false);
        assert(writes==committed_writes && event.action==MCC_HOTKEY_INACTIVE);
    }
    for (int kind=0;kind<5;kind++) {
        reset(kind==0 ? MCC_MODE_CUSTOM : MCC_MODE_BALANCED,kind==1);
        if (kind==2) ec[EC_FAN_MODE]=FAN_MODE_STATUS_MASK;
        if (kind==3) fail_read=1;
        if (kind==4) device.daily_blocked=true;
        device.hotkey_dispatch.deadline_ns=10000000000ULL;
        event=(struct mcc_hotkey_record){.boottime_ns=1000000000ULL,.active=true};
        mcc_hotkey_performance(&device,&event,true,false);
        assert(!writes && event.result && event.action==MCC_HOTKEY_PERFORMANCE_REJECTED);
    }
    reset(MCC_MODE_BALANCED,false);
    device.hotkey_dispatch.deadline_ns=10000000000ULL;
    event=(struct mcc_hotkey_record){.boottime_ns=1000000000ULL,.active=true};
    fail_write=10;
    mcc_hotkey_performance(&device,&event,true,false);
    assert(event.action==MCC_HOTKEY_PERFORMANCE_FAILED && event.result==-EIO);
    restored();
    reset(MCC_MODE_BALANCED,false);
    device.hotkey_dispatch.deadline_ns=10000000000ULL;
    event=(struct mcc_hotkey_record){.boottime_ns=1000000000ULL,.active=true};
    fail_write=10; fail_restore=11;
    mcc_hotkey_performance(&device,&event,true,false);
    assert(event.action==MCC_HOTKEY_PERFORMANCE_FAILED && event.result==-EUCLEAN && device.daily_blocked);
    /* Keep the shared header's journal helpers covered in this translation unit. */
    struct mcc_hotkey_trace trace={0};
    event.kind=mcc_hotkey_classify(true, 0xb0, false);
    mcc_hotkey_record_event(&trace,event);
    assert(trace.total==1 && !strcmp(mcc_hotkey_kind_name(event.kind),"performance"));
    assert(mcc_hotkey_route(event.kind,true,true)==MCC_HOTKEY_PERFORMANCE_BLOCKED);
    assert(!strcmp(mcc_hotkey_action_name(event.action),"performance-failed"));
    printf("PASS: production daily performance, %d write-failure points, shared bits, all prior modes, external key, unknown restore\n",total);
}
