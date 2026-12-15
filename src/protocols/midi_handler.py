#!/usr/bin/env python3
"""
MIDI Management for kSync
Handles MIDI output and scheduling
"""


import glob
import os
import time
from typing import List, Dict, Any, Optional

from protocols.cue_scheduler import CueScheduler
from protocols.dmx_handler import usb_dmx_device_paths


# Try to import rtmidi
try:
    import rtmidi

    MIDI_AVAILABLE = True
except ImportError:
    MIDI_AVAILABLE = False

# Try to import pyserial
try:
    import serial

    SERIAL_AVAILABLE = True
except ImportError:
    serial = None
    SERIAL_AVAILABLE = False


__all__ = [
    "MidiManager",
    "MidiScheduler",
    "MidiError",
    "MockMidiOut",
]


def find_serial_port() -> Optional[str]:
    """The plugged-in serial MIDI box (Arduino), or None."""
    dmx_ports = usb_dmx_device_paths()
    ports = sorted(glob.glob("/dev/ttyACM*")) + sorted(glob.glob("/dev/ttyUSB*"))
    ports = [port for port in ports if os.path.realpath(port) not in dmx_ports]
    return ports[0] if ports else None


def is_midi_cue(cue: Dict[str, Any]) -> bool:
    """Cues written before ``protocol`` existed are MIDI."""
    return cue.get("protocol") in (None, "midi")


class MockMidiOut:
    """Mock MIDI output for testing/simulation"""

    def open_port(self, port: int = 0) -> None:
        print(f"MIDI: Opened mock port {port}")

    def send_message(self, message: List[int]) -> None:
        print(f"MIDI: {message}")

    def close_port(self) -> None:
        print("MIDI: Closed mock port")

    def get_port_count(self) -> int:
        return 1

    def get_port_name(self, port: int) -> str:
        return f"Mock MIDI Port {port}"


class SerialMidiOut:
    """Serial output for Arduino MIDI controller"""

    def __init__(self, port: str = None, baud: int = 115200, timeout: float = 1.0):
        self.port = port or self._detect_port()
        self.baud = baud
        self.timeout = timeout
        self.ser = None

    def _detect_port(self):
        port = find_serial_port()
        if port:
            print(f" Auto-detected Arduino port: {port}")
            return port
        print(" No Arduino serial port detected, using default /dev/ttyACM0")
        return "/dev/ttyACM0"

    def open_port(self, port: int = 0):
        if not SERIAL_AVAILABLE:
            print("pyserial not available, using mock serial")
            self.ser = None
            return
        try:
            self.ser = serial.Serial(self.port, self.baud, timeout=self.timeout)
            time.sleep(2)  # Wait for Arduino to reset
            print(f" Serial MIDI output initialized on {self.port} @ {self.baud}")
        except Exception as e:
            print(f" Serial MIDI setup failed: {e}")
            self.ser = None

    def send_message(self, message: List[int]):
        # Not used for serial, but kept for compatibility
        pass

    def send_note_on(self, channel: int, pitch: int, velocity: int):
        cmd = f"{pitch} {velocity}\n"
        self._send(cmd)

    def send_note_off(self, channel: int, pitch: int):
        cmd = f"{pitch} 0\n"
        self._send(cmd)

    def send_control_change(self, channel: int, control: int, value: int):
        # Not implemented for Arduino serial version
        pass

    def close_port(self):
        if self.ser:
            self.ser.close()
            print("Serial MIDI: Closed port")

    def flush_buffers(self):
        """Flush input/output buffers to clear any pending commands"""
        if self.ser:
            try:
                self.ser.flushInput()  # Clear any pending input
                self.ser.flushOutput()  # Clear any pending output
                print("Serial MIDI: Buffers flushed")
            except Exception as e:
                print(f"Serial MIDI buffer flush failed: {e}")

    def send_reset_command(self):
        """Send a reset command to clear Arduino PWM state"""
        if self.ser:
            try:
                # Send all channels to 0 (turn everything off)
                for channel in range(12):  # PWM channels 0-11 (notes 60-71)
                    note = 60 + channel
                    cmd = f"noteoff {channel} {note} 0\n"
                    self.ser.write(cmd.encode("utf-8"))
                    time.sleep(0.002)  # Reduced delay for faster reset
                print("Serial MIDI: Reset command sent (all channels off)")
            except Exception as e:
                print(f"Serial MIDI reset failed: {e}")

    def _send(self, cmd: str):
        if self.ser:
            try:
                self.ser.write(cmd.encode("utf-8"))
                # Reduced delay to 5ms for faster communication with improved Arduino buffering
                # print(f"Serial MIDI Sent: {cmd.strip()}")
            except Exception as e:
                # log_error(f"Serial MIDI send failed: {e}", component="midi")
                pass
        else:
            # print(f"[MOCK] Would send to Arduino: {cmd.strip()}")
            pass


class MidiError(Exception):
    """Raised when MIDI operations fail"""

    pass


class MidiManager:
    """Manages MIDI output and message sending"""

    def __init__(
        self,
        port: int = 0,
        use_mock: bool = False,
        use_serial: bool = True,
        serial_port: str = None,
        serial_baud: int = 115200,  # Match Arduino Serial.begin
    ):
        self.port = port
        self.use_mock = use_mock
        self.use_serial = use_serial
        self.serial_port = serial_port
        self.serial_baud = serial_baud
        self.midi_out = None
        self._setup_midi()

    def _setup_midi(self) -> None:
        """Initialize MIDI or Serial output"""
        try:
            if self.use_serial:
                self.midi_out = SerialMidiOut(self.serial_port, self.serial_baud)
                self.midi_out.open_port()
            elif self.use_mock or not MIDI_AVAILABLE:
                self.midi_out = MockMidiOut()
                self.midi_out.open_port(self.port)
            else:
                self.midi_out = rtmidi.MidiOut()
                self.midi_out.open_port(self.port)
                print(f" MIDI output initialized on port {self.port}")
        except Exception as e:
            print(f" MIDI/Serial setup failed: {e}")
            print("Falling back to simulation mode")
            self.midi_out = MockMidiOut()
            self.midi_out.open_port(self.port)

    def send_note_on(self, channel: int, note: int, velocity: int) -> None:
        """Send MIDI note on message"""
        try:
            if self.use_serial:
                self.midi_out.send_note_on(channel, note, velocity)
            else:
                # MIDI channels are 0-15, but often displayed as 1-16
                channel = max(0, min(15, channel - 1))
                note = max(0, min(127, note))
                velocity = max(0, min(127, velocity))
                message = [0x90 | channel, note, velocity]
                self.midi_out.send_message(message)
                print(f" MIDI Note ON: Ch{channel+1} Note{note} Vel{velocity}")
        except Exception as e:
            print(f"Error sending note on: {e}")

    def send_note_off(self, channel: int, note: int) -> None:
        """Send MIDI note off message"""
        try:
            if self.use_serial:
                self.midi_out.send_note_off(channel, note)
            else:
                channel = max(0, min(15, channel - 1))
                note = max(0, min(127, note))
                message = [0x80 | channel, note, 0]
                self.midi_out.send_message(message)
                print(f" MIDI Note OFF: Ch{channel+1} Note{note}")
        except Exception as e:
            print(f"Error sending note off: {e}")

    def send_control_change(self, channel: int, control: int, value: int) -> None:
        """Send MIDI control change message"""
        try:
            if self.use_serial:
                self.midi_out.send_control_change(channel, control, value)
            else:
                channel = max(0, min(15, channel - 1))
                control = max(0, min(127, control))
                value = max(0, min(127, value))
                message = [0xB0 | channel, control, value]
                self.midi_out.send_message(message)
                print(f" MIDI CC: Ch{channel+1} CC{control}={value}")
        except Exception as e:
            print(f"Error sending control change: {e}")

    def send_cue_message(self, cue: Dict[str, Any]) -> None:
        """Send MIDI message based on cue data"""
        cue_type = cue.get("type")

        # If no type specified, auto-detect from velocity
        if not cue_type:
            velocity = cue.get("velocity", 0)
            if velocity > 0:
                cue_type = "note_on"
            else:
                cue_type = "note_off"

        if cue_type == "note_on":
            self.send_note_on(
                cue.get("channel", 1), cue.get("note", 60), cue.get("velocity", 64)
            )
        elif cue_type == "note_off":
            self.send_note_off(cue.get("channel", 1), cue.get("note", 60))
        elif cue_type == "control_change":
            self.send_control_change(
                cue.get("channel", 1), cue.get("control", 0), cue.get("value", 0)
            )
        else:
            print(f" Unknown MIDI cue type: {cue_type}")

    def cleanup(self) -> None:
        """Clean up MIDI resources"""
        try:
            if self.midi_out:
                self.midi_out.close_port()
                print(" MIDI output closed")
        except Exception as e:
            print(f"Error closing MIDI: {e}")


class MidiScheduler(CueScheduler):
    def __init__(self, midi_manager: MidiManager):
        super().__init__(midi_manager, "midi")

    def accepts(self, cue: Dict[str, Any]) -> bool:
        return is_midi_cue(cue)

    def send(self, cue: Dict[str, Any]) -> None:
        self.output.send_cue_message(cue)

    def reset(self, seek_time: Optional[float] = None) -> None:
        super().reset(seek_time)
        flush = getattr(getattr(self.output, "midi_out", None), "flush_buffers", None)
        if flush:
            flush()
