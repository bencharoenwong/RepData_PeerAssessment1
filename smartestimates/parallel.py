"""Independent pieces of work in worker processes, with exactly the results of a plain loop.

Used for the two embarrassingly parallel steps: as-of dates in a backtest (each date only
reads the prepared data and the skill model) and chunks of reported actuals when skills are
measured. Work is split into contiguous chunks and results come back in order, so the
output is identical to the serial run, row for row.

On Linux, in a process with no other threads, workers are forked and share the prepared
data copy-on-write, so nothing is copied or pickled. Otherwise they are started fresh
(forkserver on Linux, spawn on macOS and Windows) and each receives one pickled copy of the
shared object: forking a process that runs other threads (a database driver's, a notebook
kernel's, a second ``map_chunks``) can leave a child waiting on a lock forever.
``SMARTESTIMATES_START_METHOD`` overrides the choice.
"""
from __future__ import annotations

import itertools
import multiprocessing as mp
import os
import sys
import threading
from concurrent.futures import ProcessPoolExecutor
from typing import Any, Callable, Sequence

_SHARED: dict[int, dict[str, Any]] = {}       # one entry per running map_chunks call
_TOKENS = itertools.count()


def resolve_workers(workers: int | None) -> int:
    """None or 0 = every CPU; otherwise at least 1."""
    if not workers:
        return os.cpu_count() or 1
    return max(int(workers), 1)


def _start_method() -> str:
    method = os.environ.get("SMARTESTIMATES_START_METHOD")
    if method:
        return method
    if not sys.platform.startswith("linux"):
        return "spawn"
    return "fork" if threading.active_count() == 1 else "forkserver"


def _init(token: int, shared: dict[str, Any]) -> None:
    _SHARED[token] = shared


def _call(job):
    token, chunk = job
    s = _SHARED[token]
    return s["fn"](s["obj"], chunk, **s["kwargs"])


def split(items: Sequence, n_chunks: int) -> list[list]:
    """Contiguous, near-equal chunks in the original order."""
    items = list(items)
    n_chunks = max(1, min(n_chunks, len(items)))
    size, extra = divmod(len(items), n_chunks)
    out, start = [], 0
    for i in range(n_chunks):
        stop = start + size + (1 if i < extra else 0)
        out.append(items[start:stop])
        start = stop
    return out


def map_chunks(fn: Callable, obj: Any, items: Sequence, workers: int | None = 1, chunks_per_worker: int = 2,
               progress: Callable[[int, int], None] | None = None, **kwargs) -> list:
    """``[fn(obj, chunk, **kwargs) for chunk in chunks]`` computed by worker processes.

    ``fn`` must be a module-level function (spawned workers import it by name). Chunks are
    contiguous and results are returned in chunk order. ``progress(done, total)`` counts items.
    """
    items = list(items)
    workers = resolve_workers(workers)
    if workers <= 1 or len(items) <= 1:
        result = fn(obj, items, **kwargs)
        if progress:
            progress(len(items), len(items))
        return [result]
    chunks = split(items, workers * chunks_per_worker)
    shared, token = {"fn": fn, "obj": obj, "kwargs": kwargs}, next(_TOKENS)
    ctx = mp.get_context(_start_method())
    if ctx.get_start_method() == "fork":
        _SHARED[token] = shared                  # inherited by the forked workers, never pickled
        init, initargs = None, ()
    else:
        init, initargs = _init, (token, shared)
    results, done = [], 0
    try:
        with ProcessPoolExecutor(max_workers=min(workers, len(chunks)), mp_context=ctx,
                                 initializer=init, initargs=initargs) as pool:
            for chunk, result in zip(chunks, pool.map(_call, [(token, c) for c in chunks])):
                results.append(result)
                done += len(chunk)
                if progress:
                    progress(done, len(items))
    finally:
        _SHARED.pop(token, None)
    return results
