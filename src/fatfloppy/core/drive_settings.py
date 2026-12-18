"""Optional per-drive overrides. None always leaves a board setting alone."""

from contextlib import ExitStack, contextmanager
from copy import copy
from dataclasses import dataclass
from typing import Optional

_TIMERS = (
    ("select_us", "select", "Select", "µs"),
    ("step_us", "step", "Step", "µs"),
    ("settle_ms", "seek_settle", "Settle", "ms"),
    ("motor_ms", "motor", "Motor", "ms"),
    ("min_pre_write_us", "pre_write", "Pre-write ≥", "µs"),
    ("min_post_write_us", "post_write", "Post-write ≥", "µs"),
)


@dataclass(frozen=True)
class DriveSettings:
    select_us: Optional[int] = None
    step_us: Optional[int] = None
    settle_ms: Optional[int] = None
    motor_ms: Optional[int] = None
    pin2: Optional[bool] = None
    # A dynamic write-current signal is applied only at the track being
    # written, separately from the static settings for the whole motor run.
    tg43: bool = False
    # Minimum guards must never shorten an existing firmware delay.
    min_pre_write_us: Optional[int] = None
    min_post_write_us: Optional[int] = None

    def __post_init__(self) -> None:
        for field, _, name, _unit in _TIMERS:
            value = getattr(self, field)
            if value is not None and (
                type(value) is not int or not 0 <= value <= 65535
            ):
                raise ValueError(f"{name} delay must be an integer from 0 to 65535")
        if self.pin2 is not None and not isinstance(self.pin2, bool):
            raise ValueError("Pin 2 must be High, Low or unchanged")

        if not isinstance(self.tg43, bool) or (self.tg43 and self.pin2 is not None):
            raise ValueError("TG43 requires exclusive control of pin 2")

    @property
    def active(self) -> bool:
        return self.tg43 or self.pin2 is not None or bool(self.timers)

    @property
    def timers(self) -> dict[str, int]:
        return {
            param: value
            for field, param, _, _unit in _TIMERS
            if (value := getattr(self, field)) is not None
        }

    @property
    def summary(self) -> str:
        items = [
            f"{name} {value} {unit}"
            for field, _, name, unit in _TIMERS
            if (value := getattr(self, field)) is not None
        ]
        if self.pin2 is not None:
            items.append("Pin 2 high" if self.pin2 else "Pin 2 low")
        if self.tg43:
            items.append("TG43 · pin 2 low on writes from track 43")
        return " · ".join(items) or "Use current board settings"


class DriveSettingsError(OSError):
    """The selected options could not be safely applied or restored."""


def _restore(name, operation, *args):
    try:
        operation(*args)
    except Exception as error:
        raise DriveSettingsError(
            f"Could not restore {name}. Check board settings before continuing. {error}"
        ) from error


@contextmanager
def temporary_drive_settings(unit, settings: DriveSettings):
    """Change only selected settings for one motor run, including verification."""
    if not settings.timers and settings.pin2 is None:
        yield
        return

    from greaseweazle.tools.delays import Delays

    with ExitStack() as cleanup:
        try:
            # Read everything before writing anything. Old firmware negotiates
            # shorter delay blocks. Copy the response to preserve unknowns.
            pin = settings.pin2
            if pin is not None:
                try:
                    old_pin = unit.get_pin(2)
                except Exception as error:
                    raise DriveSettingsError(
                        f"Cannot read pin 2. Choose Unchanged or check board support. {error}"
                    ) from error
            timers = settings.timers
            original = Delays(unit) if timers else None
            if original is not None:
                updated = copy(original)
                # Older firmware negotiates a shorter block. Never extend
                # it or silently skip a requested minimum.
                for name in ("pre_write", "post_write"):
                    if name in timers:
                        current = getattr(original, name)
                        if current is None:
                            label = name.replace("_", "-")
                            raise DriveSettingsError(
                                f"Firmware does not expose the {label} delay. "
                                "Update the firmware or review the drive timing."
                            )
                        timers[name] = max(current, timers[name])
                for name, value in timers.items():
                    setattr(updated, name, value)
                # A complete seek can include homing. Allow even long belt-drive
                # steps without turning off serial timeouts.
                port = unit.ser
                seek_seconds = (512 * updated.step + updated.select) / 1_000_000 + (
                    updated.seek_settle + updated.motor
                ) / 1000
                timeout = getattr(port, "timeout", None)
                if timeout is not None and timeout < 5 + seek_seconds:
                    cleanup.callback(setattr, port, "timeout", timeout)
                    port.timeout = 5 + seek_seconds
                if any(
                    getattr(original, name) != value for name, value in timers.items()
                ):
                    cleanup.callback(_restore, "drive delays", original.update)
                    updated.update()
                    applied = Delays(unit)
                    if any(
                        getattr(applied, name) != value
                        for name, value in timers.items()
                    ):
                        raise DriveSettingsError(
                            "The board did not accept the requested timing"
                        )
            if pin is not None and pin != old_pin:
                # Restore even if the board applied a command but the reply
                # was lost. Low is a valid initial level, not a missing value.
                cleanup.callback(_restore, "pin 2", unit.set_pin, 2, old_pin)
                try:
                    unit.set_pin(2, pin)
                    if unit.get_pin(2) != pin:
                        raise OSError(
                            "The observed level does not match the requested level"
                        )
                except Exception as error:
                    raise DriveSettingsError(f"Cannot set pin 2: {error}") from error
        except DriveSettingsError:
            raise
        except Exception as error:
            raise DriveSettingsError(
                f"Could not configure drive timing: {error}"
            ) from error
        yield
