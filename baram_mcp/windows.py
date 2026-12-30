"""Independent, bounded coefficient and residual diagnostics for steady cases."""
from collections import deque
from pathlib import Path
from statistics import mean

from .progress import _progress
from .trends import _finite, force_history


def _coefficients(segment, window):
    rows = segment["tail"]
    data = dict(monitor=segment["monitor"], files=segment["files"], samples=segment["samples"],
                last_step=int(rows[-1]["Time"]), coefficients={}, status="insufficient")
    if len(rows) < 2 * window:
        return data
    data.update(status="available", first_step=int(rows[0]["Time"]))
    for key in rows[-1]:
        if key == "Time":
            continue
        previous = mean(r[key] for r in rows[:window])
        latest = [r[key] for r in rows[window:]]
        current = mean(latest)
        data["coefficients"][key] = dict(
            previous_mean=previous, mean=current, delta=_finite(current - previous),
            absolute_drift=_finite(abs(current - previous)),
            peak_to_peak=_finite(max(latest) - min(latest)))
    return data


def _residuals(project, window):
    history = deque(maxlen=window)
    log = _progress(project, history)
    data = dict(log_status=log["status"], file=log.get("log_file"),
                last_step=log["latest_complete_step"], fields={}, status="unavailable",
                sampled=log.get("stdout", {}).get("sampled", False))
    if (log["status"] not in ("finished", "incomplete") or not log["belongs_to_case"]
            or log["stderr"]["bytes"] or log["stdout"]["changed"]):
        return data
    if len(history) < window:
        data["status"] = "insufficient"
        return data
    data["first_step"] = history[0][0]
    if data["first_step"] <= log["start_step"]:
        return data
    # First initial residual per field, even if pressure is corrected repeatedly.
    names = sorted(set.intersection(*(set(row) for _, row in history)))
    rank = (9 * window + 9) // 10
    for name in names:
        values = sorted(row[name] for _, row in history)
        data["fields"][name] = dict(p90=values[rank - 1], maximum=values[-1])
    data["status"] = "available" if names else "incomplete_fields"
    return data


def iteration_windows(project: Path, window: int = 20, monitor: str | None = None) -> dict:
    """Report each contiguous series separately, without a pass/fail threshold."""
    if type(window) is not int or not 2 <= window <= 100:
        raise ValueError("window 必须是 2 至 100 的整数")
    series = force_history(project, window=2 * window, monitor=monitor)
    residuals = _residuals(project, window)
    results = [_coefficients(item, window) for item in series["results"]]
    for item in results:
        item["same_end_step"] = (item["last_step"] == residuals["last_step"]
                                 if residuals["status"] == "available" else None)
    return dict(window=window, results=results, residuals=residuals, warnings=series["warnings"],
                note="各监测段分别比较末两个等长窗口，delta 为后窗均值减前窗均值，极差取后窗。"
                     "残差取最近一个窗口完整步内各场首次初始残差，P90 使用最近秩法。"
                     "仅列出每步都有记录的场。步号相同不能证明同一次运行。"
                     "两类数据独立读取，未判断收敛。")
