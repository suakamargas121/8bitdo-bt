#define _DARWIN_C_SOURCE
#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/hid/IOHIDLib.h>
#include <ctype.h>
#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

enum {
    VENDOR_8BITDO = 0x2dc8,
    PID_ULTIMATE_2C_BOOT = 0x3208,
    REPORT_ID_BOOT = 5,
    REPORT_SIZE = 64,
    BOOT_PAYLOAD_OFFSET = 18,
    BOOT_MAX_READ = REPORT_SIZE - BOOT_PAYLOAD_OFFSET,
    BOOT_TIMEOUT_MS = 5000
};

typedef struct {
    uint8_t buf[REPORT_SIZE];
    CFIndex len;
    int ready;
    IOReturn result;
} input_state_t;

static void set_u16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v & 0xff);
    p[1] = (uint8_t)(v >> 8);
}

static void set_u32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xff);
    p[1] = (uint8_t)((v >> 8) & 0xff);
    p[2] = (uint8_t)((v >> 16) & 0xff);
    p[3] = (uint8_t)((v >> 24) & 0xff);
}

static uint16_t get_u16(const uint8_t *p) {
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8);
}

static double monotonic_seconds(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
        return 0.0;
    }
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static int parse_u32_arg(const char *s, uint32_t *out, const char *name) {
    if (!s || s[0] == '\0' || s[0] == '-' || s[0] == '+' || isspace((unsigned char)s[0])) {
        fprintf(stderr, "invalid %s: '%s'\n", name, s ? s : "");
        return -1;
    }
    errno = 0;
    char *end = NULL;
    unsigned long val = strtoul(s, &end, 0);
    if (errno != 0 || end == s || *end != '\0' || val > UINT32_MAX) {
        fprintf(stderr, "invalid %s: '%s'\n", name, s);
        return -1;
    }
    *out = (uint32_t)val;
    return 0;
}

static CFMutableDictionaryRef match_dict(int vid, int pid) {
    CFMutableDictionaryRef dict =
        CFDictionaryCreateMutable(kCFAllocatorDefault, 0,
                                  &kCFTypeDictionaryKeyCallBacks,
                                  &kCFTypeDictionaryValueCallBacks);
    CFNumberRef vid_ref = CFNumberCreate(kCFAllocatorDefault, kCFNumberIntType, &vid);
    CFNumberRef pid_ref = CFNumberCreate(kCFAllocatorDefault, kCFNumberIntType, &pid);
    CFDictionarySetValue(dict, CFSTR(kIOHIDVendorIDKey), vid_ref);
    CFDictionarySetValue(dict, CFSTR(kIOHIDProductIDKey), pid_ref);
    CFRelease(vid_ref);
    CFRelease(pid_ref);
    return dict;
}

static void input_callback(void *context, IOReturn result, void *sender,
                           IOHIDReportType type, uint32_t report_id,
                           uint8_t *report, CFIndex report_len) {
    (void)sender;
    (void)type;
    (void)report_id;
    if (!context || !report || report_len <= 0) {
        return;
    }
    input_state_t *state = (input_state_t *)context;
    state->result = result;
    state->len = report_len > REPORT_SIZE ? REPORT_SIZE : report_len;
    memcpy(state->buf, report, (size_t)state->len);
    state->ready = 1;
}

static void drain_input_reports(input_state_t *state) {
    for (int i = 0; i < 32; i++) {
        state->ready = 0;
        state->len = 0;
        SInt32 run_res = CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.0, true);
        if (!state->ready && run_res != kCFRunLoopRunHandledSource) {
            break;
        }
    }
    state->ready = 0;
    state->len = 0;
    state->result = kIOReturnSuccess;
    memset(state->buf, 0, sizeof(state->buf));
}

static IOHIDDeviceRef open_boot_device(IOHIDManagerRef *out_manager) {
    IOHIDManagerRef manager = IOHIDManagerCreate(kCFAllocatorDefault, kIOHIDOptionsTypeNone);
    if (!manager) {
        return NULL;
    }
    CFMutableDictionaryRef dict = match_dict(VENDOR_8BITDO, PID_ULTIMATE_2C_BOOT);
    IOHIDManagerSetDeviceMatching(manager, dict);
    CFRelease(dict);
    IOReturn mgr_open = IOHIDManagerOpen(manager, kIOHIDOptionsTypeNone);
    if (mgr_open != kIOReturnSuccess) {
        fprintf(stderr, "IOHIDManagerOpen failed: 0x%08x\n", mgr_open);
        CFRelease(manager);
        return NULL;
    }
    CFSetRef devices = IOHIDManagerCopyDevices(manager);
    if (!devices || CFSetGetCount(devices) == 0) {
        if (devices) CFRelease(devices);
        IOHIDManagerClose(manager, kIOHIDOptionsTypeNone);
        CFRelease(manager);
        return NULL;
    }
    IOHIDDeviceRef device = NULL;
    CFSetGetValues(devices, (const void **)&device);
    CFRetain(device);
    CFRelease(devices);
    IOReturn open_result = IOHIDDeviceOpen(device, kIOHIDOptionsTypeNone);
    if (open_result != kIOReturnSuccess) {
        fprintf(stderr, "IOHIDDeviceOpen failed: 0x%08x\n", open_result);
        CFRelease(device);
        IOHIDManagerClose(manager, kIOHIDOptionsTypeNone);
        CFRelease(manager);
        return NULL;
    }
    IOHIDDeviceScheduleWithRunLoop(device, CFRunLoopGetCurrent(), kCFRunLoopDefaultMode);
    *out_manager = manager;
    return device;
}

static IOReturn send_boot_command(IOHIDDeviceRef device, uint16_t cmd, uint16_t cmd_params,
                                  uint16_t len, uint32_t total_len, uint32_t offset,
                                  input_state_t *state) {
    uint8_t report[REPORT_SIZE];
    memset(report, 0, sizeof(report));
    report[0] = REPORT_ID_BOOT;
    set_u16(report + 1, cmd);
    set_u16(report + 3, cmd_params);
    set_u16(report + 5, len);
    set_u16(report + 7, 0);
    set_u32(report + 9, total_len);
    set_u32(report + 13, offset);

    drain_input_reports(state);

    IOReturn result = IOHIDDeviceSetReport(device, kIOHIDReportTypeOutput, REPORT_ID_BOOT,
                                           report, sizeof(report));
    if (result != kIOReturnSuccess) {
        return result;
    }

    double deadline = monotonic_seconds() + (double)BOOT_TIMEOUT_MS / 1000.0;
    for (;;) {
        double remaining = deadline - monotonic_seconds();
        if (remaining <= 0.0) {
            return kIOReturnTimeout;
        }
        double slice = remaining < 0.01 ? remaining : 0.01;
        state->ready = 0;
        state->len = 0;
        state->result = kIOReturnSuccess;
        memset(state->buf, 0, sizeof(state->buf));

        CFRunLoopRunInMode(kCFRunLoopDefaultMode, slice, true);
        if (!state->ready) {
            continue;
        }
        if (state->result != kIOReturnSuccess) {
            return state->result;
        }
        if (state->len < BOOT_PAYLOAD_OFFSET) {
            continue;
        }
        uint16_t response_cmd = get_u16(state->buf + 2);
        uint16_t response_param = get_u16(state->buf + 4);
        if (response_cmd != 0 || response_param != cmd) {
            continue;
        }
        return kIOReturnSuccess;
    }
}

static int boot_read(IOHIDDeviceRef device, input_state_t *state, uint32_t address,
                     uint8_t *out, uint16_t len) {
    if (len > BOOT_MAX_READ) len = BOOT_MAX_READ;
    IOReturn result = send_boot_command(device, 5, 0, len, len, address, state);
    if (result != kIOReturnSuccess) {
        fprintf(stderr, "read 0x%08x len %u failed: 0x%08x\n", address, len, result);
        return -1;
    }
    if (state->len < BOOT_PAYLOAD_OFFSET + len) {
        fprintf(stderr, "short response at 0x%08x: %ld bytes\n", address, (long)state->len);
        return -1;
    }
    uint16_t response_cmd = get_u16(state->buf + 2);
    uint16_t response_param = get_u16(state->buf + 4);
    if (response_cmd != 0 || response_param != 5) {
        fprintf(stderr, "unexpected read response at 0x%08x: cmd=%u param=%u\n",
                address, response_cmd, response_param);
        return -1;
    }
    memcpy(out, state->buf + BOOT_PAYLOAD_OFFSET, len);
    return len;
}

int main(int argc, char **argv) {
    const uint32_t default_address = 0x6000;
    const uint32_t default_length = 0x12400;
    const char *default_output = "ultimate2c-flash-backup-0x6000-0x12400.bin";

    uint32_t address = default_address;
    uint32_t length = default_length;
    if (argc > 1 && parse_u32_arg(argv[1], &address, "address") != 0) {
        return 1;
    }
    if (argc > 2 && parse_u32_arg(argv[2], &length, "length") != 0) {
        return 1;
    }
    if (length == 0 || address > UINT32_MAX - length) {
        fprintf(stderr, "invalid flash range: address=0x%08x length=0x%08x\n", address, length);
        return 1;
    }
    const char *output_path = argc > 3 ? argv[3] : default_output;

    int exit_code = 1;
    int write_failed = 0;
    int callback_registered = 0;
    IOHIDManagerRef manager = NULL;
    IOHIDDeviceRef device = NULL;
    FILE *out = NULL;
    uint8_t input_buffer[REPORT_SIZE];
    memset(input_buffer, 0, sizeof(input_buffer));

    device = open_boot_device(&manager);
    if (!device) {
        fprintf(stderr, "8BitDo Ultimate 2C BOOT device not found.\n");
        goto cleanup;
    }

    input_state_t state;
    memset(&state, 0, sizeof(state));
    IOHIDDeviceRegisterInputReportCallback(device, input_buffer, sizeof(input_buffer),
                                           input_callback, &state);
    callback_registered = 1;

    IOReturn id_result = send_boot_command(device, 8, 0, 4, 4, 0, &state);
    if (id_result != kIOReturnSuccess) {
        fprintf(stderr, "identify command failed: 0x%08x\n", id_result);
        goto cleanup;
    }
    if (state.len < BOOT_PAYLOAD_OFFSET + 2) {
        fprintf(stderr, "identify short response: %ld bytes\n", (long)state.len);
        goto cleanup;
    }
    uint16_t id_cmd = get_u16(state.buf + 2);
    uint16_t id_param = get_u16(state.buf + 4);
    if (id_cmd != 0 || id_param != 8) {
        fprintf(stderr, "identify unexpected response: cmd=%u param=%u\n", id_cmd, id_param);
        goto cleanup;
    }
    uint16_t pid = get_u16(state.buf + BOOT_PAYLOAD_OFFSET);
    printf("BOOT identify PID: 0x%04x\n", pid);

    uint8_t version_bytes[8];
    memset(version_bytes, 0, sizeof(version_bytes));
    if (boot_read(device, &state, 0x01017040, version_bytes, sizeof(version_bytes)) > 0) {
        printf("Version bytes @0x01017040:");
        for (size_t i = 0; i < sizeof(version_bytes); i++) printf(" %02x", version_bytes[i]);
        printf("  main=%u beta=%u\n", get_u16(version_bytes), get_u16(version_bytes + 4));
    }

    out = fopen(output_path, "wb");
    if (!out) {
        perror(output_path);
        goto cleanup;
    }

    uint8_t chunk[BOOT_MAX_READ];
    uint32_t done = 0;
    while (done < length) {
        uint16_t want = (uint16_t)((length - done) < BOOT_MAX_READ ? (length - done) : BOOT_MAX_READ);
        int got = boot_read(device, &state, address + done, chunk, want);
        if (got <= 0) {
            write_failed = 1;
            goto cleanup;
        }
        if (fwrite(chunk, 1, (size_t)got, out) != (size_t)got) {
            perror(output_path);
            write_failed = 1;
            goto cleanup;
        }
        done += (uint32_t)got;
        if ((done % 4094) < BOOT_MAX_READ || done == length) {
            printf("read %u / %u bytes\r", done, length);
            fflush(stdout);
        }
    }

    if (fclose(out) != 0) {
        perror(output_path);
        out = NULL;
        write_failed = 1;
        goto cleanup;
    }
    out = NULL;
    printf("\nSaved %u bytes to %s\n", length, output_path);
    exit_code = 0;

cleanup:
    if (out) {
        if (fclose(out) != 0) {
            perror(output_path);
            exit_code = 1;
            write_failed = 1;
        }
    }
    if (write_failed) {
        remove(output_path);
    }
    if (device) {
        if (callback_registered) {
            IOHIDDeviceRegisterInputReportCallback(device, input_buffer, sizeof(input_buffer),
                                                   NULL, NULL);
        }
        IOHIDDeviceUnscheduleFromRunLoop(device, CFRunLoopGetCurrent(), kCFRunLoopDefaultMode);
        IOHIDDeviceClose(device, kIOHIDOptionsTypeNone);
        CFRelease(device);
    }
    if (manager) {
        IOHIDManagerClose(manager, kIOHIDOptionsTypeNone);
        CFRelease(manager);
    }
    return exit_code;
}
