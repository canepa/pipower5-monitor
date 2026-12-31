"""Read-only access to the PiPower 5 over I2C, using only the standard library.

All live values sit in one 25-byte block starting at register 0. It is fetched
as a single combined transaction (write register, repeated start, read), so it
can safely run next to SunFounder's own ``pipower5`` service. Nothing but the
register address is ever written to the board.
"""

import ctypes
import fcntl
import math
import os
import random
import time
from dataclasses import dataclass

I2C_RDWR = 0x0707
I2C_M_RD = 0x0001
ADDRESS = 0x5C
REG_BLOCK = 0
BLOCK_LEN = 25
REG_SHUTDOWN_PERCENT = 143


class DeviceError(Exception):
    """The UPS could not be read, or returned implausible data."""


@dataclass(frozen=True)
class Reading:
    battery_percent: int
    battery_voltage: float
    battery_current: float  # positive while charging, negative while discharging
    input_voltage: float
    input_current: float
    output_voltage: float
    output_current: float
    plugged_in: bool
    charging: bool

    @property
    def input_power(self):
        return self.input_voltage * self.input_current

    @property
    def output_power(self):
        return self.output_voltage * self.output_current


def parse_block(data):
    """Turn the raw register block into a Reading, rejecting garbage."""
    if len(data) != BLOCK_LEN:
        raise DeviceError(f"expected {BLOCK_LEN} bytes, got {len(data)}")

    def u16(reg):
        return data[reg] | data[reg + 1] << 8

    def s16(reg):
        value = u16(reg)
        return value - 65536 if value >= 32768 else value

    reading = Reading(
        battery_percent=data[12],
        battery_voltage=u16(8) / 1000,
        battery_current=s16(10) / 1000,
        input_voltage=u16(0) / 1000,
        input_current=u16(2) / 1000,
        output_voltage=u16(4) / 1000,
        output_current=u16(6) / 1000,
        plugged_in=data[16] == 1,
        charging=data[18] == 1,
    )
    if (
        reading.battery_percent > 100
        or max(reading.battery_voltage, reading.input_voltage, reading.output_voltage) > 30
        or not any(data)
    ):
        raise DeviceError("implausible data from the UPS")
    return reading


class _Msg(ctypes.Structure):
    _fields_ = [
        ("addr", ctypes.c_uint16),
        ("flags", ctypes.c_uint16),
        ("len", ctypes.c_uint16),
        ("buf", ctypes.POINTER(ctypes.c_uint8)),
    ]


class _RdwrData(ctypes.Structure):
    _fields_ = [("msgs", ctypes.POINTER(_Msg)), ("nmsgs", ctypes.c_uint32)]


class PiPower5:
    demo = False

    def __init__(self, bus=1, address=ADDRESS):
        self.path = f"/dev/i2c-{bus}"
        self.address = address
        self._fd = None  # kept open between readings; this does not lock the bus
        self._requests = {}

    def _request(self, register, length):
        reg = (ctypes.c_uint8 * 1)(register)
        out = (ctypes.c_uint8 * length)()
        msgs = (_Msg * 2)(
            _Msg(self.address, 0, 1, reg),
            _Msg(self.address, I2C_M_RD, length, out),
        )
        return _RdwrData(msgs, 2), out

    def _read_registers(self, register, length):
        if register not in self._requests:
            self._requests[register] = self._request(register, length)
        request, out = self._requests[register]
        try:
            if self._fd is None:
                self._fd = os.open(self.path, os.O_RDWR | os.O_CLOEXEC)
            fcntl.ioctl(self._fd, I2C_RDWR, request)
        except OSError as err:
            self.close()  # the next reading starts afresh
            raise DeviceError(f"{self.path}: {err.strerror}") from err
        return bytes(out)

    def close(self):
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def read(self):
        return parse_block(self._read_registers(REG_BLOCK, BLOCK_LEN))

    def read_shutdown_percent(self):
        value = self._read_registers(REG_SHUTDOWN_PERCENT, 1)[0]
        if value > 100:
            raise DeviceError("implausible shutdown percentage")
        return value


class DemoDevice:
    """Simulated UPS: try the dashboard on any computer, without the hardware."""

    demo = True
    # (start, duration) of simulated outages, in seconds within a 9-day cycle
    OUTAGES = ((2.1 * 86400, 1500), (6.7 * 86400, 420))
    CYCLE = 9 * 86400

    def read(self, now=None):
        now = time.time() if now is None else now
        rng = random.Random(int(now))
        position = now % self.CYCLE
        percent, plugged, charging = 99.0, True, False
        for start, duration in self.OUTAGES:
            since = position - start
            if 0 <= since < duration:
                plugged, percent = False, 99 - since / 60 * 0.9
            elif 0 <= since - duration < 5400:
                low = 99 - duration / 60 * 0.9
                percent = min(99, low + (since - duration) / 60 * 0.5)
                charging = percent < 99
        hour = (now / 3600) % 24
        load = 5.2 + 1.3 * math.sin((hour - 9) / 24 * 2 * math.pi) + rng.uniform(-0.4, 0.4)
        if 2 <= hour < 2.5:  # a nightly backup job
            load += 3.5
        supply = (load * 1.06 + (6 if charging else 0)) if plugged else 0
        return Reading(
            battery_percent=round(percent),
            battery_voltage=round(6.4 + percent / 100 * 1.9, 3),
            battery_current=0.7 if charging else (0.0 if plugged else -round(load / 7.6, 3)),
            input_voltage=5.1 if plugged else 0.0,
            input_current=round(supply / 5.1, 3),
            output_voltage=5.1,
            output_current=round(load / 5.1, 3),
            plugged_in=plugged,
            charging=charging,
        )

    def read_shutdown_percent(self):
        return 25
