"""Check the stock virtual panel, display and stereo stream for a bounded run."""

from benchmarks.stock_metrics import (
    ACTIONS,
    STEPS_PER_SECOND,
    IncompleteRun,
    argument_parser,
    execute,
    run_stock,
)
from cycles_studio.panel import read_profile


class PanelCheck:
    def __init__(self, steps):
        self.steps = steps
        self.stop_step = steps - STEPS_PER_SECOND
        self.machine_step = self.stop_step + 10
        self.back_step = self.machine_step + 20
        self.led_ids = None
        self.initial_leds = None
        self.leds_changed = False
        self.play_seen = False
        self.stopped = False
        self.stereo_signal = [False, False]
        self.screens = []

    def actions(self):
        actions = {step: operations for step, operations in ACTIONS.items() if step < 92}
        for control, step in (
            ("STOP", self.stop_step),
            ("MACHINE", self.machine_step),
            ("BACK", self.back_step),
        ):
            actions[step] = (("press", (control,), {}),)
            actions[step + 5] = (("release", (control,), {}),)
        return actions

    def __call__(self, session, step, block):
        if self.led_ids is None:
            try:
                ids = {label: led for led, label in read_profile().leds.items()}
                self.led_ids = ids["PLAY"], ids["STOP"]
            except (OSError, ValueError, KeyError):
                raise IncompleteRun("panel_profile_unavailable") from None

        play_id, stop_id = self.led_ids
        leds = session.leds()
        if self.initial_leds is None:
            self.initial_leds = leds
        self.leds_changed |= leds != self.initial_leds
        if 20 <= step < self.stop_step:
            self.play_seen |= play_id in leds
        if step == self.machine_step - 1:
            self.stopped = stop_id in leds and play_id not in leds
        if step in (self.machine_step - 1, self.back_step - 1, self.steps - 1):
            frame = session.lcd()
            self.screens.append((frame.data, 0 < frame.lit() < frame.width * frame.height))
        if not all(self.stereo_signal):
            for channel, peak in enumerate(block.peaks()):
                self.stereo_signal[channel] |= peak > 0

    def checks(self, report):
        lcd_changed = (
            len(self.screens) == 3
            and all(valid for _, valid in self.screens)
            and self.screens[0][0] != self.screens[1][0]
            and self.screens[1][0] != self.screens[2][0]
        )
        return {
            "lcd_changed_after_machine_and_back": lcd_changed,
            "leds_changed": self.leds_changed,
            "play_led_seen": self.play_seen,
            "stop_led_seen": self.stopped,
            "both_pcm_channels_nonzero": all(self.stereo_signal),
            "no_pcm_losses": (
                report["pcm_continuous"]
                and report["pcm_frames_dropped_at_boot"] == 0
                and report["pcm_frames_dropped_in_workload"] == 0
            ),
        }


def run(args):
    observer = PanelCheck(args.seconds * STEPS_PER_SECOND)
    report = run_stock(
        args.stock,
        args.execution,
        args.seconds,
        actions=observer.actions(),
        paced=True,
        observer=observer,
    )
    if "pcm_continuous" in report:
        checks = observer.checks(report)
        report["checks"] = checks
        if report["status"] == "pass" and not all(checks.values()):
            report.update(status="fail", reason="stock_regression")
    return report


def main():
    parser = argument_parser(__doc__)
    parser.add_argument("--seconds", type=int, default=10, help="Requested guest seconds (2–60)")
    args = parser.parse_args()
    if not 2 <= args.seconds <= 60:
        parser.error("--seconds must be between 2 and 60")
    return execute(args, run)


if __name__ == "__main__":
    raise SystemExit(main())
