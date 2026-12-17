"""Stock checks run only after the P02 worker's isolation gates."""

import hashlib

from stock import SHA

TOUR = """
wait 1000
snap start
tap MACHINE
snap machine
tap BACK
wait 400
snap before_turn
turn 1 4 300
snap decay
tap T1 120 700
snap pad
wait 400
tap PLAY
wait 2000
snap playing
tap STOP
tap STOP
wait 500
snap stopped
"""


def validate(source, scratch, abi):
    from emu import fwcheck, fwcompare

    if hashlib.sha256(source.read_bytes()).hexdigest() != SHA:
        raise RuntimeError("Stock hash mismatch")
    steps = fwcompare.parse_script(TOUR)
    reports = []
    runs = []
    for role in ("baseline", "repeat"):
        print("P02:", role)
        report, record = fwcheck.check_build(
            str(source),
            str(scratch),
            steps=steps,
            role=role,
            timing=False,
            baseline=reports[0] if reports else None,
        )
        if record is None:
            return dict(
                passed=False,
                role=role,
                failed_stages=[
                    name for name, stage in report["stages"].items() if not stage["passed"]
                ],
            )
        reports.append(report)
        runs.append(record)

    from stock_session import evaluate

    return evaluate(source, scratch, abi, reports, runs)
