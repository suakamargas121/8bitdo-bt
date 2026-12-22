// controller_rumble_direct.m
//
// Buzzes the controller by writing Xbox Bluetooth rumble packets straight to
// its HID output report 3 with IOHIDDeviceSetReport - the same packet SDL
// sends, bypassing GameController/CoreHaptics entirely.
//
//   clang -fobjc-arc controller_rumble_direct.m -framework Foundation \
//         -framework IOKit -o build/controller_rumble_direct
//   ./build/controller_rumble_direct [vid pid]
//
// Alternates both motors full on / off six times, about 1.2 s apart. This is
// the ground-truth test for the firmware's rumble chain: if this vibrates but
// gc_rumble_test does not, the firmware path works and the caller (Apple
// haptics, or the game) is the problem; if neither vibrates, the firmware's
// output report plumbing is broken.
//
// Defaults: VID 0x045E PID 0x0B22 (the Xbox Elite identity used by the macOS
// patch). Pass e.g. `0x045E 0x0B13` for the Windows Xbox Wireless identity.
#import <Foundation/Foundation.h>
#import <IOKit/hid/IOHIDManager.h>
#import <IOKit/hid/IOHIDKeys.h>
#include <ctype.h>
#include <errno.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

static IOHIDDeviceRef g_dev = NULL;
static volatile sig_atomic_t g_stop = 0;

static void handle_signal(int sig) {
    (void)sig;
    g_stop = 1;
}

static int parse_u16_arg(const char *s, uint16_t *out, const char *name) {
    if (!s || s[0] == '\0' || s[0] == '-' || s[0] == '+' || isspace((unsigned char)s[0])) {
        fprintf(stderr, "invalid %s: '%s'\n", name, s ? s : "");
        return -1;
    }
    errno = 0;
    char *end = NULL;
    unsigned long val = strtoul(s, &end, 0);
    if (errno != 0 || end == s || *end != '\0' || val > 0xFFFFul) {
        fprintf(stderr, "invalid %s: '%s' (expected 0x0000..0xFFFF)\n", name, s);
        return -1;
    }
    *out = (uint16_t)val;
    return 0;
}

static void dev_cb(void *ctx, IOReturn res, void *sender, IOHIDDeviceRef dev) {
    (void)ctx;
    (void)sender;
    if (g_dev || !dev || res != kIOReturnSuccess) {
        return;
    }
    IOReturn r = IOHIDDeviceOpen(dev, kIOHIDOptionsTypeNone);
    if (r == kIOReturnSuccess) {
        CFRetain(dev);
        g_dev = dev;
        printf("device matched (open ok)\n");
        fflush(stdout);
    } else {
        fprintf(stderr, "device matched (open failed: 0x%08x)\n", r);
    }
}

int main(int argc, char **argv) {
    uint16_t vid = 0x045E;
    uint16_t pid = 0x0B22;
    if (argc == 3) {
        if (parse_u16_arg(argv[1], &vid, "vid") != 0 ||
            parse_u16_arg(argv[2], &pid, "pid") != 0) {
            return 2;
        }
    } else if (argc != 1) {
        fprintf(stderr, "usage: %s [vid pid]\n", argv[0]);
        return 2;
    }

    signal(SIGINT, handle_signal);
    signal(SIGTERM, handle_signal);

    @autoreleasepool {
        int exit_code = 1;
        int mgr_opened = 0;
        IOHIDManagerRef mgr = IOHIDManagerCreate(kCFAllocatorDefault, kIOHIDOptionsTypeNone);
        if (!mgr) {
            fprintf(stderr, "IOHIDManagerCreate failed\n");
            return 1;
        }

        NSArray *m = @[ @{ @kIOHIDVendorIDKey: @(vid), @kIOHIDProductIDKey: @(pid) } ];
        IOHIDManagerSetDeviceMatchingMultiple(mgr, (__bridge CFArrayRef)m);
        IOHIDManagerRegisterDeviceMatchingCallback(mgr, dev_cb, NULL);
        IOHIDManagerScheduleWithRunLoop(mgr, CFRunLoopGetCurrent(), kCFRunLoopDefaultMode);

        IOReturn open_res = IOHIDManagerOpen(mgr, kIOHIDOptionsTypeNone);
        if (open_res != kIOReturnSuccess) {
            fprintf(stderr, "IOHIDManagerOpen failed: 0x%08x\n", open_res);
            goto cleanup;
        }
        mgr_opened = 1;

        printf("looking for VID 0x%04x PID 0x%04x...\n", vid, pid);
        fflush(stdout);

        for (int w = 0; !g_dev && !g_stop && w < 30; w++) {
            [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.1]];
        }
        if (g_stop) {
            printf("interrupted\n");
            exit_code = 130;
            goto cleanup;
        }
        if (!g_dev) {
            printf("no device\n");
            goto cleanup;
        }

        // SDL's Xbox BT rumble packet: [03 0F LT RT LOW HIGH FF 00 EB]
        for (int i = 0; i < 6 && !g_stop; i++) {
            uint8_t pkt[9] = { 0x03, 0x0F, 0x00, 0x00, 0x00, 0x00, 0xFF, 0x00, 0xEB };
            if (i % 2 == 0) { pkt[4] = 0xFF; pkt[5] = 0xFF; }  // both motors full
            IOReturn r = IOHIDDeviceSetReport(g_dev, kIOHIDReportTypeOutput, 0x03, pkt, sizeof pkt);
            printf("buzz %d: %s\n", i + 1, r == kIOReturnSuccess ? "sent ok" : "FAILED");
            fflush(stdout);
            for (int t = 0; t < 24 && !g_stop; t++) {
                [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.05]];
            }
        }
        if (g_stop) {
            printf("interrupted; motors stopped\n");
            exit_code = 130;
        } else {
            printf("done\n");
            exit_code = 0;
        }

cleanup:
        if (g_dev) {
            uint8_t stop_pkt[9] = { 0x03, 0x0F, 0x00, 0x00, 0x00, 0x00, 0xFF, 0x00, 0xEB };
            (void)IOHIDDeviceSetReport(g_dev, kIOHIDReportTypeOutput, 0x03, stop_pkt, sizeof stop_pkt);
            IOHIDDeviceClose(g_dev, kIOHIDOptionsTypeNone);
            CFRelease(g_dev);
            g_dev = NULL;
        }
        if (mgr) {
            IOHIDManagerRegisterDeviceMatchingCallback(mgr, NULL, NULL);
            IOHIDManagerUnscheduleFromRunLoop(mgr, CFRunLoopGetCurrent(), kCFRunLoopDefaultMode);
            if (mgr_opened) {
                IOHIDManagerClose(mgr, kIOHIDOptionsTypeNone);
            }
            CFRelease(mgr);
        }
        return exit_code;
    }
}
