"""Batch orchestration: ProcessPoolExecutor, resume, per-file failure isolation.

Uses ProcessPoolExecutor (not srw.batch's ThreadPoolExecutor) because acr
dispatches per-file tool calls from within a single Python process — real
parallelism across files needs a process pool, unlike srw.batch which just
launches whole `srw run` subprocesses (already separate OS processes, so
threads suffice there).

Parallelism default follows the lab's standing rule: never guess a "safe"
concurrency number from CPU count. `--workers` defaults to None, which means
"one worker slot per file" (mirrors srw.batch's own
`max_workers = args.max_parallel or len(jobs)` pattern) — the real per-machine
ceiling is I/O-bound and must be measured with iostat/iotop, not assumed.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path
from typing import Callable, Optional

from tqdm import tqdm

from acr.config import BatchConfig
from acr.report import schema
from acr.report.schema import FileReport
from acr.report.writer import load_json_report, report_path_for, should_skip_for_resume, write_json_report


PROGRESS_INTERVAL_S = 1.0


def _write_status(status_file: Path, name: str, started: float, last_check: str) -> None:
    try:
        status_file.write_text(f"{name}\t{started}\t{last_check}\n")
    except OSError:
        pass  # a progress display problem must never affect a result


def read_running(status_dir: Path) -> list[tuple[str, float, str]]:
    """(file name, seconds running, last finished check) for each file being examined now,
    longest-running first. Reads the small status files the workers keep up to date."""
    now = time.time()
    running = []
    for f in Path(status_dir).glob("*.status"):
        try:
            name, started, last = f.read_text().rstrip("\n").split("\t")
            running.append((name, max(0.0, now - float(started)), last))
        except (OSError, ValueError):
            continue
    return sorted(running, key=lambda r: -r[1])


def format_running(running: list[tuple[str, float, str]], max_names: int = 2) -> str:
    """One line for the progress bar: the file(s) being examined, how long, and the last check done."""
    def clock(sec: float) -> str:
        m, s = divmod(int(sec), 60)
        h, m = divmod(m, 60)
        return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
    parts = []
    for name, sec, last in running[:max_names]:
        parts.append(f"{name} {clock(sec)}" + (f" (after {last})" if last and last != "-" else ""))
    if len(running) > max_names:
        parts.append(f"+{len(running) - max_names} more")
    return "; ".join(parts)


def _file_signature(path: Path):
    """(size, modification time) of the file, or None when it cannot be read."""
    try:
        st = path.stat()
        return (st.st_size, st.st_mtime_ns)
    except OSError:
        return None


def _changed_while_examined(path: Path, before) -> Optional[str]:
    """Why this file's result cannot be trusted, or None. Checked after the examination."""
    if before is None:
        return None  # it could not be read at the start either; the checks already say so
    after = _file_signature(path)
    if after is None:
        return ("the file was no longer readable when its examination finished (drive unplugged or "
                "share disconnected?); the checks that ran are not a result for this file. "
                "Reconnect and rerun, and it will be examined again")
    if after != before:
        return ("the file changed while it was being examined (size or modification time differ "
                "from the start); rerun to examine it again")
    return None


def _run_worker_safe(worker_fn: Callable, path: Path, mode: str, mode_config,
                     status_dir: Optional[str] = None) -> FileReport:
    """Runs in the child process. Wraps the entire worker body so one bad
    file (subprocess timeout, missing binary, unexpected exception) never
    halts the batch — it's captured as TOOL_FAILURE instead of raising."""
    origin = getattr(getattr(mode_config, "batch", None), "origin", None)
    status_file = Path(status_dir) / f"{os.getpid()}.status" if status_dir else None
    if status_file is not None:
        started = time.time()
        _write_status(status_file, path.name, started, "-")
        schema.progress_callback = lambda check: _write_status(status_file, path.name, started, check)
    before = _file_signature(path)
    try:
        report = worker_fn(path, mode_config)
        changed = _changed_while_examined(path, before)
        if changed:
            # A drive pulled or a share dropped mid-file leaves checks that failed on read errors,
            # not on the file. Such a report must not count as complete, so resume will redo it.
            report = FileReport(path=path, mode=mode, overall_status="TOOL_FAILURE", error=changed)
    except Exception as e:
        report = FileReport(path=path, mode=mode, overall_status="TOOL_FAILURE", error=str(e))
    finally:
        schema.progress_callback = None
        if status_file is not None:
            try:
                status_file.unlink()
            except OSError:
                pass
    report.origin = origin
    return report


def run_batch(
    files: list[Path],
    batch: BatchConfig,
    mode: str,
    worker_fn: Callable,
    mode_config,
    log: logging.Logger,
) -> list[FileReport]:
    to_process: list[Path] = []
    results: list[FileReport] = []

    for f in files:
        if batch.resume and should_skip_for_resume(batch.report_dir, f):
            existing = load_json_report(batch.report_dir, f)
            resumed = FileReport.from_json_dict(existing, f)
            resumed.report_file = report_path_for(batch.report_dir, f).name
            results.append(resumed)
        else:
            to_process.append(f)

    log.info(
        f"{len(files)} file(s) found; {len(results)} already complete (resume), "
        f"{len(to_process)} to process"
    )

    if not to_process:
        return results

    max_workers = batch.workers or len(to_process)

    status_dir = tempfile.mkdtemp(prefix="acr_progress_")
    try:
        with ProcessPoolExecutor(max_workers=max_workers) as executor:
            futures = {
                executor.submit(_run_worker_safe, worker_fn, f, mode, mode_config, status_dir): f
                for f in to_process
            }
            pending = set(futures)
            with tqdm(total=len(futures), desc=f"acr {mode}", dynamic_ncols=True) as bar:
                while pending:
                    done, pending = wait(pending, timeout=PROGRESS_INTERVAL_S, return_when=FIRST_COMPLETED)
                    for future in done:
                        f = futures[future]
                        report = future.result()  # _run_worker_safe never raises
                        results.append(report)
                        write_json_report(report, batch.report_dir)
                        for c in report.checks:
                            level = {
                                "FAIL": logging.ERROR, "TOOL_FAILURE": logging.ERROR,
                                "WARN": logging.WARNING,
                            }.get(c.status, logging.DEBUG)
                            log.log(level, f"{f.name}: {c}")
                        log.info(f"{f.name}: {report.file_status}")
                        bar.update(1)
                    # keeps the clock moving and shows what a long file is doing
                    bar.set_postfix_str(format_running(read_running(Path(status_dir))), refresh=True)
    finally:
        shutil.rmtree(status_dir, ignore_errors=True)

    return results
