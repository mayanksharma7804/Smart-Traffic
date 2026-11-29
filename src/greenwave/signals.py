"""Two-phase signal controller with a fixed-time plan, pre-emption and recovery.

Phase MAIN serves GT Road (both directions); phase CROSS serves the side street.
Every change goes amber -> all-red -> green, and a green is never cut below the
minimum green, so pre-emption never produces an unsafe change.
"""

from __future__ import annotations

from dataclasses import dataclass

MAIN, CROSS = "MAIN", "CROSS"
GREEN, AMBER, ALL_RED = "G", "A", "R"


@dataclass(frozen=True)
class Timing:
    amber: int = 3
    all_red: int = 2
    min_green: int = 7
    startup_lost: float = 2.0

    @property
    def intergreen(self) -> int:
        return self.amber + self.all_red


@dataclass(frozen=True)
class Plan:
    cycle: int
    green_main: int
    green_cross: int


def webster_plan(y_main: float, y_cross: float, timing: Timing, c_min: int = 60, c_max: int = 150) -> Plan:
    """Webster's optimum cycle C0 = (1.5L + 5) / (1 - Y), greens split by flow ratio."""
    lost = 2 * (timing.intergreen + timing.startup_lost)
    y_total = y_main + y_cross
    c0 = c_max if y_total >= 0.95 else (1.5 * lost + 5) / (1 - y_total)
    cycle = int(round(max(c_min, min(c_max, c0))))
    green_total = cycle - 2 * timing.intergreen
    g_main = int(round(green_total * y_main / y_total))
    g_main = max(timing.min_green + 3, min(green_total - timing.min_green - 3, g_main))
    return Plan(cycle, g_main, green_total - g_main)


class SignalController:
    def __init__(self, plan: Plan, offset: int, timing: Timing | None = None) -> None:
        self.plan = plan
        self.offset = offset
        self.timing = timing or Timing()
        self.phase = MAIN
        self.state = GREEN
        self.t_in_state = 0.0
        self.override: str | None = None  # "MAIN" while pre-empted
        self.recovery_left = 0.0  # seconds of CROSS green owed after a pre-emption
        self.preempted_since: float | None = None

    # --- plan -----------------------------------------------------------
    def planned_phase(self, t: float) -> str:
        p = self.plan
        pos = (t + self.offset) % p.cycle
        if p.green_main <= pos < p.green_main + self.timing.intergreen + p.green_cross:
            return CROSS
        return MAIN

    def sync(self, t: float) -> None:
        """Start the controller in the state the plan dictates at time t (no history)."""
        p, tm = self.plan, self.timing
        pos = (t + self.offset) % p.cycle
        if pos < p.green_main:
            self.phase, self.state, self.t_in_state = MAIN, GREEN, pos + tm.min_green
        elif pos < p.green_main + tm.amber:
            self.phase, self.state, self.t_in_state = MAIN, AMBER, pos - p.green_main
        elif pos < p.green_main + tm.intergreen:
            self.phase, self.state, self.t_in_state = MAIN, ALL_RED, pos - p.green_main - tm.amber
        elif pos < p.green_main + tm.intergreen + p.green_cross:
            self.phase, self.state = CROSS, GREEN
            self.t_in_state = pos - p.green_main - tm.intergreen + tm.min_green
        elif pos < p.green_main + tm.intergreen + p.green_cross + tm.amber:
            self.phase, self.state = CROSS, AMBER
            self.t_in_state = pos - (p.green_main + tm.intergreen + p.green_cross)
        else:
            self.phase, self.state = CROSS, ALL_RED
            self.t_in_state = pos - (p.green_main + tm.intergreen + p.green_cross + tm.amber)

    # --- queries ----------------------------------------------------------
    def is_green(self, phase: str) -> bool:
        return self.state == GREEN and self.phase == phase

    def green_elapsed(self) -> float:
        return self.t_in_state if self.state == GREEN else 0.0

    def colour(self, phase: str) -> str:
        if self.phase != phase:
            return "R"
        return {GREEN: "G", AMBER: "Y", ALL_RED: "R"}[self.state]

    def main_green_left(self, t: float) -> float:
        """Seconds of MAIN green left if nobody intervenes (0 if MAIN is not green)."""
        if not self.is_green(MAIN):
            return 0.0
        floor = max(0.0, self.timing.min_green - self.t_in_state)
        if self.override == MAIN:
            return float("inf")
        if self.recovery_left > 0 or self.planned_phase(t) != MAIN:
            return floor
        pos = (t + self.offset) % self.plan.cycle
        left = (
            self.plan.green_main - pos if pos < self.plan.green_main else self.plan.cycle - pos + self.plan.green_main
        )
        return max(floor, left)

    def time_to_main_green(self) -> float:
        """Fastest possible time until MAIN shows green, if we asked for it now."""
        tm = self.timing
        if self.phase == MAIN:
            if self.state == GREEN:
                return 0.0
            # MAIN is closing; it must finish, give CROSS its minimum green, then return.
            rest = (tm.amber - self.t_in_state) if self.state == AMBER else 0.0
            if self.state == ALL_RED:
                rest = tm.all_red - self.t_in_state
            elif self.state == AMBER:
                rest += tm.all_red
            return rest + tm.min_green + tm.intergreen
        if self.state == GREEN:
            return max(0.0, tm.min_green - self.t_in_state) + tm.intergreen
        if self.state == AMBER:
            return tm.amber - self.t_in_state + tm.all_red
        return tm.all_red - self.t_in_state

    # --- control ----------------------------------------------------------
    def preempt(self, t: float) -> None:
        if self.override != MAIN:
            self.override = MAIN
            self.preempted_since = t

    def release(self) -> None:
        if self.override == MAIN:
            self.override = None
            self.preempted_since = None
            self.recovery_left = float(self.plan.green_cross)

    def step(self, t: float, dt: float = 1.0) -> None:
        tm = self.timing
        if self.override is not None:
            desired = self.override
        elif self.recovery_left > 0:
            desired = CROSS
        else:
            desired = self.planned_phase(t)

        self.t_in_state += dt
        if self.state == GREEN:
            if self.phase == CROSS and self.recovery_left > 0:
                self.recovery_left = max(0.0, self.recovery_left - dt)
            if desired != self.phase and self.t_in_state >= tm.min_green:
                self.state, self.t_in_state = AMBER, 0.0
        elif self.state == AMBER and self.t_in_state >= tm.amber:
            self.state, self.t_in_state = ALL_RED, 0.0
        elif self.state == ALL_RED and self.t_in_state >= tm.all_red:
            self.phase = CROSS if self.phase == MAIN else MAIN
            self.state, self.t_in_state = GREEN, 0.0
