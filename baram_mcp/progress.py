"""Bounded log snapshots for local, steady OpenFOAM runs. No process control."""
from pathlib import Path
import os
import re

from .reader import NUM, RESIDUAL, case_dir, decode_log, folder, inspect, numeric, read, regular
from .restart import _item, _same_path
from .settings import _dictionary

STATUS = {
    "not_started": "尚无求解日志。",
    "ambiguous": "存在多个候选求解日志，未选择或混合不同运行的记录。",
    "history": "日志路径与本算例不符，数据仅作历史记录。",
    "unverified": "来源、完整性或标准错误输出需复核。",
    "incomplete": "日志尚未完整结束，无法仅据文件确认进程是否存活。",
    "finished": "本路径的日志有正常结束记录，未核验场和气动力收敛。",
    "failed": "日志中有明确的异常标志。",
    "unreadable": "日志不可安全读取，或读取时已被替换。",
}
HEAD, TAIL = 65536, 1 << 20
_TIME = re.compile(r"Time\s*=\s*(\d{1,18})")
_DONE = re.compile(fr"ExecutionTime\s*=\s*({NUM})\s*s\s+ClockTime\s*=\s*({NUM})\s*s")
_CONTINUITY = re.compile(fr"continuity errors\s*:\s*sum local\s*=\s*({NUM}),\s*"
                         fr"global\s*=\s*({NUM}),\s*cumulative\s*=\s*({NUM})")
_FATAL = re.compile(r"FOAM FATAL|floating point exception\b(?! trapping)|\bnan\b|\binf\b|"
                    r"segmentation fault|mpi_abort|job aborted|error reported|failed to launch|"
                    r"\baccess violation\b|aborting job", re.I)


def _snapshot(path):
    """Read complete lines, retaining a bounded prefix and suffix of large logs."""
    if not os.path.lexists(path):
        return "", "", {"bytes": 0, "sampled": False, "partial": False, "changed": False}
    before = inspect(path)
    if not before or not regular(path):
        raise ValueError("unsafe log")
    size = before.st_size
    sampled = size > HEAD + TAIL
    with path.open("rb") as f:
        if not os.path.samestat(before, os.fstat(f.fileno())) or not regular(path):
            raise ValueError("log replaced")
        if sampled:
            head = f.read(HEAD).rpartition(b"\n")[0]
            f.seek(size - TAIL)
            data = f.read(TAIL).partition(b"\n")[2]  # drop any initial partial record
        else:
            head, data = b"", f.read(size)
        after = inspect(path)
        if not after or not os.path.samestat(before, after) or not regular(path) or after.st_size < size:
            raise ValueError("log rotated")
    partial = bool(data and not data.endswith(b"\n"))
    complete, _, trailing = data.rpartition(b"\n")
    flags = {"bytes": size, "sampled": sampled, "partial": partial,
             "changed": (size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)}
    # A fatal diagnostic may be the very last bytes before a process dies.
    flags["partial_error"] = bool(_FATAL.search(trailing.decode("utf-8", "replace")))
    return decode_log(head), decode_log(complete), flags


def _last_step(tail, result, history=None):
    """Do not mix residuals from a new unfinished step with the previous one."""
    step, residuals, continuity, first = None, {}, {}, {}
    for line in tail.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("Time"):
            m = _TIME.fullmatch(line)
            if m:
                step = result["latest_seen_step"] = int(m[1])
                residuals, continuity, first = {}, {}, {}
            elif re.match(r"Time\s*=", line):
                raise ValueError("expected integer steady step")
        if step is None:
            continue
        m = RESIDUAL.search(line)
        c = _CONTINUITY.search(line)
        done = _DONE.fullmatch(line)
        if m:
            if len(m[1]) > 80 or (m[1] not in residuals and len(residuals) >= 64):
                raise ValueError("invalid field count or name length")
            if not numeric(m[2]) or not numeric(m[3]) or len(m[4]) > 12:
                raise OverflowError
            first.setdefault(m[1], float(m[2]))
            residuals[m[1]] = dict(initial=float(m[2]), final=float(m[3]), iterations=int(m[4]))
        elif c:
            if not all(numeric(n) for n in c.groups()):
                raise OverflowError
            continuity = dict(zip(("local_sum", "global", "cumulative"), map(float, c.groups())))
        elif done:
            if not all(numeric(n) for n in done.groups()):
                raise OverflowError
            result.update(latest_complete_step=step, residuals=residuals, continuity=continuity,
                          execution_s=float(done[1]), clock_s=float(done[2]))
            if history is not None:
                if history and history[-1][0] + 1 != step:
                    history.clear()
                history.append((step, first))
            step = None


def _parse(root, result, history=None):
    if not folder(root):
        raise ValueError("unsafe directory")
    application = None
    try:
        ctl = _dictionary(read(root / "system/controlDict", 524288))
        application = ctl.get("application")
        limit = ctl.get("endTime")
        if isinstance(limit, str) and numeric(limit):
            result["end_time"] = float(limit)
        result["stop_at"] = str(ctl.get("stopAt", ""))[:40]
    except (OSError, ValueError):
        pass
    names = ["stdout.log"]
    if isinstance(application, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_+-]{0,79}", application):
        names.append("log." + application)
    candidates = [name for name in names if os.path.lexists(root / name)]
    result.update(log_candidates=candidates, log_file=None)
    if len(candidates) > 1:
        return "ambiguous"
    name = candidates[0] if candidates else "stdout.log"
    head, tail, out = _snapshot(root / name)
    err_head, err_tail, err = _snapshot(root / "stderr.log")
    result.update(stdout=out, stderr=err, log_file=name if candidates else None)
    header = head + "\n" + tail
    source, build = _item(header, "Case"), _item(header, "Build")
    belongs = bool(source and _same_path(source, root))
    runs = re.findall(r"(?m)^Create mesh for time[ \t]*=[ \t]*(\d{1,18})[ \t\r]*$", header)
    n = _item(header, "nProcs")
    count = int(n) if n.isdigit() and len(n) < 8 else None
    start = int(runs[0]) if len(runs) == 1 else None
    result.update(belongs_to_case=belongs, start_step=start, build=build[:120] or None,
                  date=_item(header, "Date")[:32], clock=_item(header, "Time")[:32],
                  n_procs=count, fatal=any(_FATAL.search(t) for t in (header, err_head, err_tail))
                  or out.get("partial_error", False) or err.get("partial_error", False))
    try:
        _last_step(tail, result, history)
    except OverflowError:
        result["fatal"] = True
    done, seen = result["latest_complete_step"], result["latest_seen_step"]
    result["end_marker_seen"] = bool(re.search(r"(?m)^End\s*(?:Finalising parallel run\s*)?\Z", tail))
    if source and not belongs:
        return "history"
    if result["fatal"]:
        return "failed"
    if not out["bytes"] and not err["bytes"]:
        return "not_started"
    if not belongs or not build or not count or start is None:
        return "unverified"
    if (out["changed"] or out["partial"] or err["changed"] or err["partial"] or
            not result["end_marker_seen"] or
            (count > 1 and not re.search(r"(?m)^Finalising parallel run\s*\Z", tail))):
        return "incomplete"
    if (err["bytes"] or done is None or done != seen or done <= start or
            len(re.findall(r"(?m)^End[ \t\r]*$", header)) != 1):
        return "unverified"
    result["normal_end"] = True
    return "finished"


def run_progress(project: Path) -> dict:
    return _progress(project)


def _progress(project, history=None):
    result = dict(start_step=None, latest_complete_step=None, latest_seen_step=None,
                  belongs_to_case=False, normal_end=False, fatal=False, end_marker_seen=False,
                  build=None, residuals={}, continuity={}, execution_s=None, clock_s=None, end_time=None)
    try:
        state = _parse(case_dir(project), result, history)
    except (OSError, ValueError):
        state = "unreadable"
    result.update(status=state, status_text=STATUS[state],
                  note="仅解析稳态日志。已完成步以完整 ExecutionTime 行为准，end_time 是当前字典上限。"
                       "sampled 为真时只读前 64 KiB 和末 1 MiB，无法排除中段异常。"
                       "同路径的旧运行仍可能留下完整记录，日志不证明本次进程存活或计算成功。")
    return result
