"""Timing for optional held-paddle taps; no Bluetooth or wall-clock dependency."""


def valid_rate(value):
    return type(value) is int and value in (0, 5, 6, 7, 8, 9)


def valid_delay(value):
    return type(value) is int and value in (50, 75, 100, 125, 250, 375, 425, 500, 750)


def valid_max_shifts(value):
    return type(value) is int and value in (2, 3, 4, 5)


class ShiftRepeat:
    pulse_seconds = .05

    def __init__(self):
        self.reset()

    def reset(self):
        self.held = self.output = False
        self.rate = 0
        self.native = False
        self.count = 0
        self.deadline = self.next_press = None

    def step(self, held, rate, now, delay_ms=100, max_shifts=5, *, native=False):
        if not valid_max_shifts(max_shifts):
            raise ValueError('Max auto-shifts must be 2, 3, 4 or 5')
        if not held:self.count=0
        if not valid_rate(rate):
            raise ValueError('Shift repeat rate must be 0 (None) or an integer from 5 to 9')
        if not valid_delay(delay_ms):
            raise ValueError('Repeat delay must be 50, 75, 100, 125, 250, 375, 425, 500 or 750 ms')
        if not held or native:
            self.output = held
            self.deadline = self.next_press = None
        elif not self.held or self.rate != rate or self.native:
            self.output = True
            if not self.held:self.count=1
            self.deadline = now + self.pulse_seconds
            self.next_press = now + 1 / rate + delay_ms / 1000 if rate else None
        elif self.deadline is not None and now >= self.deadline:
            if self.output:
                self.output = False
                # Never burst to catch up after a stalled event loop, and leave
                # an observable release before the next press.
                self.deadline = max(self.next_press, now + self.pulse_seconds) if rate and self.count < max_shifts else None
            else:
                self.count += 1
                self.output = True
                self.deadline = now + self.pulse_seconds
                self.next_press = now + 1 / rate
        self.held, self.rate, self.native = held, rate, native
        return self.output
