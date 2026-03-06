#!/usr/bin/env python3
"""
Creative BT-W3X Configuration Tool
===================================
Controls Creative BT-W3X USB Bluetooth transmitter settings without
the Creative management application.

Zero dependencies - uses only macOS system frameworks via ctypes.
Works on any M-series Mac with Python 3.

Usage:
    python3 bt-w3x-config.py                   # Show current status
    python3 bt-w3x-config.py --set-rate 96000   # Set sample rate
    python3 bt-w3x-config.py --set-rate 48000   # Set sample rate
    python3 bt-w3x-config.py --set-rate 44100   # Set sample rate
    python3 bt-w3x-config.py --info             # Show device info
    python3 bt-w3x-config.py --bt-devices       # Show connected BT devices
"""

import argparse
import ctypes
import sys
import threading
import time
from ctypes import (
    CFUNCTYPE,
    POINTER,
    Structure,
    byref,
    c_bool,
    c_char_p,
    c_double,
    c_int,
    c_int32,
    c_long,
    c_uint8,
    c_uint32,
    c_void_p,
    create_string_buffer,
)

# ============================================================
# Constants
# ============================================================
CREATIVE_VID = 0x041E
BTW3X_PID = 0x312F

# Creative protocol
MAGIC = 0x5A
HID_REPORT_ID = 0x03

CMD_PROTOCOL_INFO = 0x09
CMD_BT_DEVICE = 0x6B

SYSINFO_PROTOCOL = 0x00
SYSINFO_BT_MAC = 0x01
SYSINFO_FIRMWARE = 0x02
SYSINFO_SERIAL = 0x03
SYSINFO_PRODUCT_NAME = 0x07

BT_CONNECTION_STATUS = 0x01
BT_DEVICE_INFO = 0x06

# IOKit/CF constants
kIOHIDReportTypeOutput = 1
kCFStringEncodingUTF8 = 0x08000100
kCFNumberSInt32Type = 3

CFIndex = c_long
IOHIDReportCallback = CFUNCTYPE(
    None, c_void_p, c_int32, c_void_p, c_int, c_uint32, POINTER(c_uint8), CFIndex,
)

# ============================================================
# Framework loading (lazy)
# ============================================================
_iokit = None
_cf = None
_ca = None


def _get_cf():
    global _cf
    if _cf is None:
        _cf = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
        )
        _cf.CFStringCreateWithCString.restype = c_void_p
        _cf.CFStringCreateWithCString.argtypes = [c_void_p, c_char_p, c_uint32]
        _cf.CFRelease.argtypes = [c_void_p]
        _cf.CFGetTypeID.restype = ctypes.c_ulong
        _cf.CFGetTypeID.argtypes = [c_void_p]
        _cf.CFNumberGetTypeID.restype = ctypes.c_ulong
        _cf.CFNumberGetValue.restype = c_bool
        _cf.CFNumberGetValue.argtypes = [c_void_p, c_int, c_void_p]
        _cf.CFSetGetCount.restype = CFIndex
        _cf.CFSetGetCount.argtypes = [c_void_p]
        _cf.CFSetGetValues.argtypes = [c_void_p, POINTER(c_void_p)]
        _cf.CFRunLoopGetCurrent.restype = c_void_p
        _cf.CFRunLoopRunInMode.restype = c_int32
        _cf.CFRunLoopRunInMode.argtypes = [c_void_p, c_double, c_bool]
    return _cf


def _get_iokit():
    global _iokit
    if _iokit is None:
        _iokit = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/IOKit.framework/IOKit"
        )
        _iokit.IOHIDManagerCreate.restype = c_void_p
        _iokit.IOHIDManagerCreate.argtypes = [c_void_p, c_uint32]
        _iokit.IOHIDManagerSetDeviceMatching.argtypes = [c_void_p, c_void_p]
        _iokit.IOHIDManagerOpen.restype = c_int32
        _iokit.IOHIDManagerOpen.argtypes = [c_void_p, c_uint32]
        _iokit.IOHIDManagerCopyDevices.restype = c_void_p
        _iokit.IOHIDManagerCopyDevices.argtypes = [c_void_p]
        _iokit.IOHIDDeviceGetProperty.restype = c_void_p
        _iokit.IOHIDDeviceGetProperty.argtypes = [c_void_p, c_void_p]
        _iokit.IOHIDDeviceGetService.restype = c_uint32
        _iokit.IOHIDDeviceGetService.argtypes = [c_void_p]
        _iokit.IOHIDDeviceCreate.restype = c_void_p
        _iokit.IOHIDDeviceCreate.argtypes = [c_void_p, c_uint32]
        _iokit.IOHIDDeviceOpen.restype = c_int32
        _iokit.IOHIDDeviceOpen.argtypes = [c_void_p, c_uint32]
        _iokit.IOHIDDeviceClose.restype = c_int32
        _iokit.IOHIDDeviceClose.argtypes = [c_void_p, c_uint32]
        _iokit.IOHIDDeviceSetReport.restype = c_int32
        _iokit.IOHIDDeviceSetReport.argtypes = [
            c_void_p, c_int, CFIndex, c_void_p, CFIndex,
        ]
        _iokit.IOHIDDeviceScheduleWithRunLoop.argtypes = [
            c_void_p, c_void_p, c_void_p,
        ]
        _iokit.IOHIDDeviceRegisterInputReportCallback.argtypes = [
            c_void_p, POINTER(c_uint8), CFIndex, IOHIDReportCallback, c_void_p,
        ]
    return _iokit


def _cf_str(s):
    return _get_cf().CFStringCreateWithCString(None, s.encode(), kCFStringEncodingUTF8)


def _hid_get_int_prop(dev, key):
    cf = _get_cf()
    k = _cf_str(key)
    v = _get_iokit().IOHIDDeviceGetProperty(dev, k)
    cf.CFRelease(k)
    if v and cf.CFGetTypeID(v) == cf.CFNumberGetTypeID():
        r = c_int32()
        cf.CFNumberGetValue(v, kCFNumberSInt32Type, byref(r))
        return r.value
    return None


# ============================================================
# CoreAudio API
# ============================================================
class AudioObjectPropertyAddress(Structure):
    _fields_ = [
        ("mSelector", c_uint32),
        ("mScope", c_uint32),
        ("mElement", c_uint32),
    ]


def _fourcc(s):
    return int.from_bytes(s.encode("ascii"), "big")


def _get_coreaudio():
    global _ca
    if _ca is None:
        _ca = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/CoreAudio.framework/CoreAudio"
        )
        _ca.AudioObjectGetPropertyDataSize.restype = c_int32
        _ca.AudioObjectGetPropertyDataSize.argtypes = [
            c_uint32, POINTER(AudioObjectPropertyAddress),
            c_uint32, c_void_p, POINTER(c_uint32),
        ]
        _ca.AudioObjectGetPropertyData.restype = c_int32
        _ca.AudioObjectGetPropertyData.argtypes = [
            c_uint32, POINTER(AudioObjectPropertyAddress),
            c_uint32, c_void_p, POINTER(c_uint32), c_void_p,
        ]
        _ca.AudioObjectSetPropertyData.restype = c_int32
        _ca.AudioObjectSetPropertyData.argtypes = [
            c_uint32, POINTER(AudioObjectPropertyAddress),
            c_uint32, c_void_p, c_uint32, c_void_p,
        ]
    return _ca


def find_creative_audio_device():
    ca = _get_coreaudio()
    prop = AudioObjectPropertyAddress(_fourcc("dev#"), _fourcc("glob"), 0)
    size = c_uint32()
    ca.AudioObjectGetPropertyDataSize(1, byref(prop), 0, None, byref(size))
    num = size.value // 4
    devices = (c_uint32 * num)()
    ca.AudioObjectGetPropertyData(1, byref(prop), 0, None, byref(size), devices)

    fallback = (None, None)
    for dev_id in devices:
        name_prop = AudioObjectPropertyAddress(_fourcc("name"), _fourcc("glob"), 0)
        ns = c_uint32(256)
        nb = create_string_buffer(256)
        ca.AudioObjectGetPropertyData(dev_id, byref(name_prop), 0, None, byref(ns), nb)
        name = nb.value.decode()
        if "Creative" not in name and "BT-W3X" not in name:
            continue
        out_prop = AudioObjectPropertyAddress(_fourcc("stm#"), _fourcc("outp"), 0)
        ss = c_uint32()
        ret = ca.AudioObjectGetPropertyDataSize(dev_id, byref(out_prop), 0, None, byref(ss))
        if ret == 0 and ss.value > 0:
            return dev_id, name
        if fallback[0] is None:
            fallback = (dev_id, name)
    return fallback


def get_current_sample_rate(dev_id):
    ca = _get_coreaudio()
    prop = AudioObjectPropertyAddress(_fourcc("nsrt"), _fourcc("glob"), 0)
    sr = c_double()
    size = c_uint32(8)
    ret = ca.AudioObjectGetPropertyData(dev_id, byref(prop), 0, None, byref(size), byref(sr))
    return int(sr.value) if ret == 0 else None


def get_available_sample_rates(dev_id):
    ca = _get_coreaudio()
    prop = AudioObjectPropertyAddress(_fourcc("nsr#"), _fourcc("glob"), 0)
    size = c_uint32()
    ret = ca.AudioObjectGetPropertyDataSize(dev_id, byref(prop), 0, None, byref(size))
    if ret != 0 or size.value == 0:
        return []

    class AudioValueRange(Structure):
        _fields_ = [("mMinimum", c_double), ("mMaximum", c_double)]

    num = size.value // 16
    ranges = (AudioValueRange * num)()
    ca.AudioObjectGetPropertyData(dev_id, byref(prop), 0, None, byref(size), ranges)
    return sorted({int(r.mMinimum) for r in ranges})


def get_current_physical_format(dev_id):
    ca = _get_coreaudio()
    prop_s = AudioObjectPropertyAddress(_fourcc("stm#"), _fourcc("outp"), 0)
    ss = c_uint32()
    ret = ca.AudioObjectGetPropertyDataSize(dev_id, byref(prop_s), 0, None, byref(ss))
    if ret != 0 or ss.value == 0:
        return None
    streams = (c_uint32 * (ss.value // 4))()
    ca.AudioObjectGetPropertyData(dev_id, byref(prop_s), 0, None, byref(ss), streams)
    if len(streams) == 0:
        return None

    stream_id = streams[0]
    prop_f = AudioObjectPropertyAddress(_fourcc("pft "), _fourcc("glob"), 0)
    fs = c_uint32(40)
    fb = (c_uint8 * 40)()
    ret = ca.AudioObjectGetPropertyData(stream_id, byref(prop_f), 0, None, byref(fs), fb)
    if ret != 0:
        return None

    sr = c_double.from_buffer_copy(bytes(fb[0:8]))
    channels = int.from_bytes(bytes(fb[28:32]), "little")
    bits = int.from_bytes(bytes(fb[32:36]), "little")
    return {"channels": channels, "bits": bits, "sample_rate": int(sr.value)}


def set_sample_rate(dev_id, rate):
    ca = _get_coreaudio()
    prop = AudioObjectPropertyAddress(_fourcc("nsrt"), _fourcc("glob"), 0)
    sr = c_double(float(rate))
    return ca.AudioObjectSetPropertyData(dev_id, byref(prop), 0, None, 8, byref(sr)) == 0


# ============================================================
# IOKit HID Device
# ============================================================
class BTW3XDevice:
    def __init__(self):
        self._dev = None
        self._received = []
        self._report_buf = None
        self._cb_ref = None
        self._run_loop_mode = None
        self._shutdown = None
        self._thread = None

    def _on_report(self, ctx, result, sender, rtype, rid, report, rlen):
        self._received.append(bytes(report[:rlen]))

    def open(self):
        iokit = _get_iokit()
        cf = _get_cf()

        # Use IOHIDManager to discover the device
        mgr = iokit.IOHIDManagerCreate(None, 0)
        iokit.IOHIDManagerSetDeviceMatching(mgr, None)
        iokit.IOHIDManagerOpen(mgr, 0)

        devset = iokit.IOHIDManagerCopyDevices(mgr)
        if not devset:
            print("ERROR: No HID devices found.")
            return False

        n = cf.CFSetGetCount(devset)
        devs = (c_void_p * n)()
        cf.CFSetGetValues(devset, devs)

        svc_id = None
        for i in range(n):
            d = devs[i]
            vid = _hid_get_int_prop(d, "VendorID")
            pid = _hid_get_int_prop(d, "ProductID")
            if vid == CREATIVE_VID and pid == BTW3X_PID:
                # Interface 0 has PrimaryUsagePage=0x000C and contains
                # the 0xFF01 vendor collection with Report ID 3
                if _hid_get_int_prop(d, "PrimaryUsagePage") == 0x000C:
                    svc_id = iokit.IOHIDDeviceGetService(d)

        cf.CFRelease(devset)

        if svc_id is None:
            print("ERROR: Creative BT-W3X not found!")
            print("Make sure the device is plugged in.")
            return False

        # Create a fresh IOHIDDeviceRef from the service (required for
        # proper input report callback delivery)
        self._dev = iokit.IOHIDDeviceCreate(None, svc_id)
        ret = iokit.IOHIDDeviceOpen(self._dev, 0)
        if ret != 0:
            print("ERROR: Could not open HID device.")
            cf.CFRelease(self._dev)
            self._dev = None
            return False

        # Register input report callback
        self._report_buf = (c_uint8 * 65)()
        self._cb_ref = IOHIDReportCallback(self._on_report)
        iokit.IOHIDDeviceRegisterInputReportCallback(
            self._dev, self._report_buf, 65, self._cb_ref, None,
        )

        # Schedule on main thread with a custom run loop mode
        self._run_loop_mode = cf.CFStringCreateWithCString(
            None, b"BTW3X_HID", kCFStringEncodingUTF8,
        )
        main_rl = cf.CFRunLoopGetCurrent()
        iokit.IOHIDDeviceScheduleWithRunLoop(self._dev, main_rl, self._run_loop_mode)

        # Background thread continuously runs the run loop to receive reports
        self._shutdown = threading.Event()
        ready = threading.Event()

        def _read_loop():
            rl = cf.CFRunLoopGetCurrent()
            iokit.IOHIDDeviceScheduleWithRunLoop(self._dev, rl, self._run_loop_mode)
            ready.set()
            while not self._shutdown.is_set():
                cf.CFRunLoopRunInMode(self._run_loop_mode, 1.0, False)

        self._thread = threading.Thread(target=_read_loop, daemon=True)
        self._thread.start()
        ready.wait()

        # Drain any pending reports
        time.sleep(0.3)
        self._received.clear()
        return True

    def close(self):
        if self._dev:
            if self._shutdown:
                self._shutdown.set()
            _get_iokit().IOHIDDeviceClose(self._dev, 0)
            _get_cf().CFRelease(self._dev)
            if self._run_loop_mode:
                _get_cf().CFRelease(self._run_loop_mode)
            self._dev = None

    def send_creative_cmd(self, cmd, data=None):
        """Send a Creative protocol command (0x5A framing) and return the response."""
        if data is None:
            data = []
        inner = [MAGIC, cmd, len(data)] + list(data)
        inner += [0x00] * (64 - len(inner))
        # IOKit SetReport requires report ID in the data buffer
        payload = [HID_REPORT_ID] + inner
        buf = (c_uint8 * 65)(*payload)

        # Drain stale reports
        self._received.clear()
        time.sleep(0.05)
        self._received.clear()

        ret = _get_iokit().IOHIDDeviceSetReport(
            self._dev, kIOHIDReportTypeOutput, HID_REPORT_ID, buf, 65,
        )
        if ret != 0:
            return None

        time.sleep(0.2)

        # Find the matching response
        for rb in self._received:
            if len(rb) < 4 or rb[0] != HID_REPORT_ID or rb[1] != MAGIC:
                continue
            resp_cmd = rb[2]
            resp_len = rb[3]
            resp_data = rb[4:4 + resp_len] if resp_len > 0 else b""
            if resp_cmd == cmd:
                return {"cmd": resp_cmd, "len": resp_len, "data": resp_data, "error": False}
            if resp_cmd == 0x02 and len(resp_data) >= 1 and resp_data[0] == cmd:
                return {"cmd": resp_cmd, "len": resp_len, "data": resp_data, "error": True}
        return None

    def read_async_responses(self):
        """Read any remaining async responses from the last command."""
        time.sleep(0.15)
        results = []
        for rb in self._received:
            if len(rb) < 4 or rb[0] != HID_REPORT_ID or rb[1] != MAGIC:
                continue
            resp_cmd = rb[2]
            resp_len = rb[3]
            resp_data = rb[4:4 + resp_len] if resp_len > 0 else b""
            if resp_cmd != 0x02:
                results.append({"cmd": resp_cmd, "len": resp_len, "data": resp_data})
        self._received.clear()
        return results

    def get_firmware_version(self):
        r = self.send_creative_cmd(CMD_PROTOCOL_INFO, [SYSINFO_FIRMWARE])
        if r and not r["error"] and len(r["data"]) >= 3:
            return r["data"][2:].decode("ascii", errors="replace").rstrip("\x00")
        return None

    def get_serial_number(self):
        r = self.send_creative_cmd(CMD_PROTOCOL_INFO, [SYSINFO_SERIAL])
        if r and not r["error"] and len(r["data"]) >= 2:
            return r["data"][1:].decode("ascii", errors="replace").rstrip("\x00")
        return None

    def get_bt_mac(self):
        r = self.send_creative_cmd(CMD_PROTOCOL_INFO, [SYSINFO_BT_MAC])
        if r and not r["error"] and len(r["data"]) >= 7:
            mac_bytes = r["data"][1:7]
            return ":".join(f"{b:02X}" for b in mac_bytes)
        return None

    def get_product_name(self):
        r = self.send_creative_cmd(CMD_PROTOCOL_INFO, [SYSINFO_PRODUCT_NAME])
        if r and not r["error"] and len(r["data"]) >= 2:
            return r["data"][1:].decode("ascii", errors="replace").rstrip("\x00")
        return None

    def get_connected_bt_devices(self):
        devices = []

        def _parse_device_report(d):
            if len(d) < 9 or d[0] != 0x06:
                return None
            mac = ":".join(f"{b:02X}" for b in d[2:8])
            name = d[8:].decode("utf-8", errors="replace").rstrip("\x00").strip()
            return {"mac": mac, "name": name, "type": f"0x{d[1]:02X}"}

        r = self.send_creative_cmd(CMD_BT_DEVICE, [BT_DEVICE_INFO])
        if r and not r["error"]:
            entry = _parse_device_report(r["data"])
            if entry and entry["name"]:
                devices.append(entry)

        async_resps = self.read_async_responses()
        for ar in async_resps:
            if ar["cmd"] == CMD_BT_DEVICE:
                entry = _parse_device_report(ar["data"])
                if entry and entry["name"] and not any(e["mac"] == entry["mac"] for e in devices):
                    devices.append(entry)
        return devices

    def get_connection_status(self):
        r = self.send_creative_cmd(CMD_BT_DEVICE, [BT_CONNECTION_STATUS])
        if r and not r["error"] and len(r["data"]) >= 2:
            return r["data"][1]
        return None


# ============================================================
# Commands
# ============================================================
def show_status():
    print("=" * 55)
    print("  Creative BT-W3X Configuration Tool")
    print("=" * 55)

    dev_id, dev_name = find_creative_audio_device()
    if dev_id:
        fmt = get_current_physical_format(dev_id)
        rates = get_available_sample_rates(dev_id)
        print(f"\n  Audio Device: {dev_name}")
        if fmt:
            print(f"  Current Format: {fmt['channels']}ch, {fmt['bits']}bit, {fmt['sample_rate']}Hz")
        if rates:
            print(f"  Available Rates: {', '.join(str(r) for r in rates)} Hz")
    else:
        print("\n  Audio Device: NOT FOUND")

    dev = BTW3XDevice()
    if dev.open():
        fw = dev.get_firmware_version()
        serial = dev.get_serial_number()
        mac = dev.get_bt_mac()
        name = dev.get_product_name()
        conn = dev.get_connection_status()

        print(f"\n  Product Name: {name or 'Unknown'}")
        print(f"  Firmware: {fw or 'Unknown'}")
        print(f"  Serial: {serial or 'Unknown'}")
        print(f"  BT MAC: {mac or 'Unknown'}")
        print(f"  BT Connected: {'Yes' if conn else 'No'}")

        bt_devices = dev.get_connected_bt_devices()
        if bt_devices:
            print(f"\n  Connected BT Devices:")
            for bd in bt_devices:
                print(f"    - {bd['name']} ({bd['mac']})")

        dev.close()
    else:
        print("\n  HID Device: Could not open")

    print()


def show_device_info():
    dev = BTW3XDevice()
    if not dev.open():
        return

    print("\nDevice Information:")
    print(f"  Product:  {dev.get_product_name()}")
    print(f"  Firmware: {dev.get_firmware_version()}")
    print(f"  Serial:   {dev.get_serial_number()}")
    print(f"  BT MAC:   {dev.get_bt_mac()}")

    r = dev.send_creative_cmd(CMD_PROTOCOL_INFO, [SYSINFO_PROTOCOL])
    if r and not r["error"]:
        print(f"  Protocol: {r['data'].hex()}")

    dev.close()

    dev_id, _ = find_creative_audio_device()
    if dev_id:
        fmt = get_current_physical_format(dev_id)
        rates = get_available_sample_rates(dev_id)
        sr = get_current_sample_rate(dev_id)
        print(f"\nAudio:")
        if fmt:
            print(f"  Format:    {fmt['channels']}ch, {fmt['bits']}bit, {fmt['sample_rate']}Hz")
        elif sr:
            print(f"  Rate:      {sr} Hz")
        if rates:
            print(f"  Available: {', '.join(str(r) for r in rates)} Hz")


def show_bt_devices():
    dev = BTW3XDevice()
    if not dev.open():
        return

    conn = dev.get_connection_status()
    print(f"\nBT Connection: {'Active' if conn else 'Inactive'}")

    bt_devices = dev.get_connected_bt_devices()
    if bt_devices:
        print("Connected Devices:")
        for bd in bt_devices:
            print(f"  {bd['name']}")
            print(f"    MAC: {bd['mac']}")
            for k, v in bd.items():
                if k not in ("name", "mac"):
                    print(f"    {k}: {v}")
    else:
        print("No connected devices found.")

    dev.close()


def set_audio_rate(rate):
    dev_id, _ = find_creative_audio_device()
    if not dev_id:
        print("ERROR: Creative BT-W3X audio device not found!")
        return False

    available = get_available_sample_rates(dev_id)
    if rate not in available:
        print(f"ERROR: Rate {rate} Hz not available.")
        print(f"Available rates: {', '.join(str(r) for r in available)} Hz")
        return False

    current = get_current_sample_rate(dev_id)
    if current == rate:
        print(f"Sample rate already set to {rate} Hz")
        return True

    print(f"Setting sample rate: {current} Hz -> {rate} Hz...")
    if set_sample_rate(dev_id, rate):
        time.sleep(0.5)
        new_rate = get_current_sample_rate(dev_id)
        print(f"Success! Current rate: {new_rate} Hz")
        return True
    else:
        print("ERROR: Failed to set sample rate.")
        return False


def main():
    parser = argparse.ArgumentParser(
        description="Creative BT-W3X Configuration Tool",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s                     Show current status
  %(prog)s --set-rate 96000    Set to 96kHz (high quality)
  %(prog)s --set-rate 48000    Set to 48kHz (standard)
  %(prog)s --set-rate 44100    Set to 44.1kHz (CD quality)
  %(prog)s --info              Show device info
  %(prog)s --bt-devices        Show BT devices

Note: The Creative app uses an encrypted protocol (AES-256-GCM)
for advanced settings like EQ, profiles, and codec selection.
Audio quality (sample rate) can be changed via CoreAudio.
""",
    )
    parser.add_argument(
        "--set-rate", type=int, metavar="HZ",
        help="Set audio sample rate (44100, 48000, or 96000)",
    )
    parser.add_argument("--info", action="store_true", help="Show device info")
    parser.add_argument("--bt-devices", action="store_true", help="Show connected BT devices")

    args = parser.parse_args()

    if args.set_rate:
        set_audio_rate(args.set_rate)
    elif args.info:
        show_device_info()
    elif args.bt_devices:
        show_bt_devices()
    else:
        show_status()


if __name__ == "__main__":
    main()
