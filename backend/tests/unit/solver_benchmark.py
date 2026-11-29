import argparse
import json
import resource
import tracemalloc
from math import comb
from time import perf_counter

from solver_performance_cases import (
    generation_result,
    independent_problem,
    lab_problem,
    reprocessing_result,
)

from app.domain.scheduling.solver import SolverStatus
from tests.unit.test_feasible_solver import RecordingControl


class CancellationControl(RecordingControl):
    requested_at: float | None = None

    def report_progress(self, progress):
        super().report_progress(progress)
        if self.requested_at is None:
            self.requested_at = perf_counter()
            self.cancel_after = self.polls


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("case", choices=("independent", "teachers", "reprocessing", "cancellation"))
    parser.add_argument("size", type=int)
    args = parser.parse_args()
    control = (
        CancellationControl() if args.case == "cancellation"
        else RecordingControl(cancel_after=5_000_000)
    )
    if args.case == "independent":
        data = independent_problem(args.size)
        search_space = 2 ** args.size
    else:
        selected = args.size // 2
        data = lab_problem(args.size, selected)
        search_space = comb(args.size, selected)

    tracemalloc.start()
    start = perf_counter()
    if args.case == "reprocessing":
        result = reprocessing_result(data, selected, control)
    else:
        result = generation_result(data, control)
    finished = perf_counter()
    elapsed = finished - start
    cancellation_seconds = (
        finished - control.requested_at
        if isinstance(control, CancellationControl) and control.requested_at is not None
        else None
    )
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    print(json.dumps({
        "case": args.case,
        "size": args.size,
        "theoretical_candidates": search_space,
        "elapsed_seconds_with_tracing": round(elapsed, 6),
        "peak_python_bytes": peak,
        "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "cancellation_polls": control.polls,
        "status": result.status.value,
        "variants": len(result.variants),
        "cancellation_seconds": cancellation_seconds,
    }), flush=True)
    if args.case == "cancellation":
        if (
            result.status is not SolverStatus.CANCELLED
            or result.variants
            or cancellation_seconds is None
            or cancellation_seconds > 2
        ):
            raise SystemExit(1)
    elif result.status is not SolverStatus.SOLVED:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
