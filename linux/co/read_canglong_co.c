/* Read the 16 Curve Optimizer slots on the audited Fire Range board.
 * Build with RyzenAdj v0.19.0 transport sources; see LAOYING_CO_20261129_CN.md.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "ryzenadj.h"

static int field_matches(const char *path, const char *expected)
{
    char value[128];
    FILE *file = fopen(path, "r");
    if (!file)
        return 0;
    int ok = fgets(value, sizeof(value), file) != NULL;
    fclose(file);
    if (!ok)
        return 0;
    value[strcspn(value, "\r\n")] = '\0';
    return strcmp(value, expected) == 0;
}

int main(int argc, char **argv)
{
    if (argc != 2 || strcmp(argv[1], "--read") != 0) {
        fprintf(stderr, "Usage: %s --read (read 16 CO values, no adjustment)\n", argv[0]);
        return 2;
    }
    if (!field_matches("/sys/class/dmi/id/board_name", "CANGLONG Series-X6xR55xY") ||
        !field_matches("/sys/class/dmi/id/bios_version", "N.1.40MRO57") ||
        cpuid_get_family() != FAM_FIRERANGE ||
        !field_matches("/sys/devices/system/cpu/cpu0/cache/index3/shared_cpu_list", "0-7,16-23") ||
        !field_matches("/sys/devices/system/cpu/cpu8/cache/index3/shared_cpu_list", "8-15,24-31")) {
        fputs("Board, BIOS or two-CCD topology does not match the captured machine.\n", stderr);
        return 1;
    }
    if (geteuid() != 0) {
        fputs("Reading the SMU mailbox requires root.\n", stderr);
        return 1;
    }

    /* Bound the transport's response polling. Only publish a complete vector. */
    alarm(10);
    os_access_obj_t *access = init_os_access_obj();
    if (!access)
        return 1;
    smu_t smu = get_smu(access, TYPE_PSMU);
    int result = 1;
    int values[16];
    if (!smu) {
        fputs("Fire Range SMU handshake failed.\n", stderr);
        goto out;
    }
    for (unsigned slot = 0; slot < 16; slot++) {
        smu_service_args_t args = { .arg0 = ((slot / 8) << 28) | ((slot % 8) << 20) };
        /* RSMU GetDldoPsmMargin, fixed query. No setter or raw command option. */
        uint32_t status = smu_service_req(smu, 0xD5, &args);
        int offset = (int16_t)(args.arg0 & UINT16_MAX);
        if (status != REP_MSG_OK || offset < -50 || offset > 30 ||
            (args.arg0 != (uint16_t)offset && args.arg0 != (uint32_t)offset)) {
            fprintf(stderr, "Invalid CO reply for slot %u: status=0x%x arg0=0x%x\n",
                    slot, status, args.arg0);
            goto out;
        }
        values[slot] = offset;
    }
    printf("[");
    for (unsigned slot = 0; slot < 16; slot++)
        printf("%s%d", slot ? "," : "", values[slot]);
    puts("]");
    result = 0;
out:
    free(smu);
    free_os_access_obj(access);
    return result;
}
