"""Check the latest BARAM forceCoeffs row against a paired forces monitor."""
import math
from pathlib import Path
import re

from .reader import SAFE, case_dir, entries, folder, numeric, read, regular
from .settings import _dictionary, _pick, _sub, _value

_COEFFS = ["Cd", "Cl", "CmPitch"]
_LOADS = [f"{kind}_{axis}" for kind in ("total", "pressure", "viscous") for axis in "xyz"]


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _same(a, b):
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) == 3 and all(_same(x, y) for x, y in zip(a, b))
    return (isinstance(a, float) and isinstance(b, float)
            and math.isclose(a, b, rel_tol=6e-6, abs_tol=1e-12))


def _table(base, name, start, steps, title, columns):
    dirs = [p for p in entries(base) if numeric(p.name) and folder(p)]
    _require(dirs and max(float(p.name) for p in dirs) == start and
             sum(float(p.name) == start for p in dirs) == 1, f"{name} 最新段与日志不符")
    path = base / str(start) / name
    _require(regular(path), f"缺少 {name}")
    data = read(path, 2 << 20)
    lines = data.splitlines()
    _require(data.endswith("\n") and lines and lines[0].strip() == "# " + title,
             f"{name} 截断或文件类型不符")
    meta, row, idx = {}, None, 0
    header = False
    for line in lines[1:]:
        line = line.strip()
        if not line:
            continue
        if line.startswith("#"):
            _require(not header, f"{name} 表头重复")
            s = line[1:].strip()
            if s.split() == ["Time", *columns]:
                header = True
            elif s:
                k, sep, v = s.partition(":")
                k = k.strip()
                _require(sep and k not in meta and len(meta) < 24, f"{name} 表头不符")
                meta[k] = _value(v.strip())
            continue
        values = line.split()
        _require(header and len(values) == len(columns)+1 and all(map(numeric, values))
                 and idx < len(steps) and float(values[0]) == steps[idx],
                 f"{name} 步号、列或数值异常")
        row = list(map(float, values[1:]))
        idx += 1
    _require(idx == len(steps), f"{name} 缺少日志末步")
    return meta, row


def _log(root, name, ref):
    log = read(root / "stdout.log", 16 << 20)
    starts = re.findall(r"(?m)^Create mesh for time[ \t]*=[ \t]*(\d+)\s*$", log)
    steps = [int(v) for v in re.findall(r"(?m)^Time[ \t]*=[ \t]*(\d+)\s*$", log)]
    _require(len(starts) == 1 and steps and len(steps) == len(re.findall(r"(?m)^Time[ \t]*=", log))
             and all(step == int(starts[0])+i for i, step in enumerate(steps, 1))
             and log.endswith("\n") and re.search(r"(?m)^End\s*(?:Finalising parallel run\s*)?\Z", log)
             and "FOAM FATAL" not in log, "仅支持完整结束、整数步长为 1 的单次运行日志")
    for tag in ("forces " + name + "_forces", "forceCoeffs " + name):
        blocks = re.findall(r"(?m)^" + re.escape(tag) + r":[ \t]*\r?\n((?:[ \t]+[^\n]*\n)+)", log)
        _require(len(blocks) == 1, "日志中的监测器名称不匹配或重复")
        p = re.findall(r"Reference pressure \(pRef\) set to (\S+)", blocks[0])
        _require(len(p) == 1 and numeric(p[0]) and _same(float(p[0]), ref["pRef"]), "日志 pRef 不符")
    for key in ("Aref", "lRef", "magUInf", "rhoInf"):
        values = re.findall(r"(?m)^[ \t]+" + key + r"[ \t]*:[ \t]*(\S+)", blocks[0])
        _require(len(values) == 1 and numeric(values[0]) and _same(float(values[0]), ref[key]),
                 f"日志 {key} 与字典不符")
    return int(starts[0]), steps


def _check(root, result):
    control = _dictionary(read(root / "system/controlDict", 524288))
    functions = _sub(control, "functions")
    names = [n for n in functions if _sub(functions, n).get("type") == "forceCoeffs"]
    _require(len(names) == 1 and SAFE.fullmatch(names[0]) and not names[0].endswith("."),
             "仅支持单个具名 forceCoeffs 监测器")
    name = names[0]
    common = "patches CofR pRef"
    ref = _pick(functions[name], common + " Aref lRef rhoInf magUInf liftDir dragDir pitchAxis coefficients")
    forces = _sub(functions, name + "_forces")
    pair = _pick(forces, common)
    _require(forces.get("type") == "forces" and isinstance(ref.get("patches"), list)
             and ref["patches"] and pair.get("patches") == ref["patches"]
             and isinstance(ref.get("CofR"), list) and isinstance(ref.get("pRef"), float)
             and _same(ref.get("pRef"), pair.get("pRef")) and _same(ref.get("CofR"), pair.get("CofR"))
             and ref.get("coefficients") == _COEFFS, "力与力系数监测器的边界、压力、参考点或系数列不符")
    _require(all(isinstance(ref.get(k), float) and ref[k] > 0 for k in ("Aref","lRef","rhoInf","magUInf")),
             "缺少正的归一化参数")
    thermo = _dictionary(read(root / "constant/thermophysicalProperties", 524288))
    rho = _pick(_sub(_sub(thermo, "mixture"), "equationOfState"), "rho")
    _require(_sub(thermo, "thermoType").get("equationOfState") == "rhoConst"
             and _same(rho.get("rho"), ref["rhoInf"]), "仅支持与 rhoInf 一致的定密度工况")
    start, steps = _log(root, name, ref)
    result.update(monitor=name, segment=start, time=steps[-1])
    post = root / "postProcessing"
    cm, row = _table(post/name, "coefficient.dat", start, steps, "Force and moment coefficients", _COEFFS)
    fm, f = _table(post/(name + "_forces"), "force.dat", start, steps, "Force", _LOADS)
    mm, m = _table(post/(name + "_forces"), "moment.dat", start, steps, "Moment", _LOADS)
    _require(all(_same(h.get("CofR"), ref["CofR"]) for h in (cm, fm, mm)), "载荷文件参考点不一致")
    for key in ("Aref", "lRef", "magUInf", "dragDir", "liftDir"):
        _require(_same(ref.get(key), cm.get(key)), f"系数表头 {key} 与字典不符")
    if "rhoInf" in cm:
        _require(_same(ref["rhoInf"], cm["rhoInf"]), "系数表头密度不符")
    # BARAM's generated dictionary often omits pitchAxis. The output header gives its sign.
    pitch = cm.get("pitchAxis")
    _require(_same(ref.setdefault("pitchAxis", pitch), pitch), "俯仰轴不符")
    axes = [ref[k] for k in ("dragDir", "liftDir", "pitchAxis")]
    _require(all(isinstance(a, list) and len(a) == 3 and _same(math.hypot(*a), 1.) for a in axes)
             and all(abs(sum(x*y for x,y in zip(a,b))) < 3e-6
                     for i,a in enumerate(axes) for b in axes[:i]), "三个方向并非正交单位向量")
    for key, axis in zip(("rollAxis", "yawAxis", "sideDir"), axes):
        if key in cm:
            _require(_same(cm[key], axis), f"表头 {key} 方向不符")
    q = .5 * ref["rhoInf"] * ref["magUInf"]**2
    scale = q * ref["Aref"]
    _require(0 < scale < math.inf and 0 < scale*ref["lRef"] < math.inf, "归一化分母异常")
    result.update(reference=ref, total_force_N=f[:3], total_moment_Nm=m[:3], dynamic_pressure_Pa=q,
                  reported=dict(zip(_COEFFS, row)), recomputed={}, abs_error={}, limits={})
    for key, axis, load, divisor, observed in zip(_COEFFS, axes, (f,f,m), (scale,scale,scale*ref["lRef"]), row):
        expected = math.fsum(v*a for v,a in zip(load[:3], axis))/divisor
        diff = abs(expected-observed)
        limit = max(1e-10, 3e-6*abs(observed))
        _require(math.isfinite(diff), "系数重算溢出")
        result["recomputed"][key] = expected
        result["abs_error"][key] = diff
        result["limits"][key] = limit
        if diff > limit:
            result["issues"].append(f"{key} 超出舍入容差")


def crosscheck_loads(project: Path) -> dict:
    """Check normalization and signs only. Never infer convergence."""
    result = {"issues": [], "note": "按日志末步比对同段的总力和总矩，假设 SI、全局坐标与定密度。"
              "动压取 0.5ρ∞U∞²。力投影除以动压与面积之积，力矩另除参考弦长。"
              "俯仰轴以系数表头为准。容差取 1e−10 与系数绝对值乘 3e−6 的较大值。"
              "无法仅据文件证明同一工况来源、实际来流、气动收敛或物理精度。"}
    try:
        _check(case_dir(project), result)
    except ValueError as exc:
        result["issues"].append(str(exc)[:128])
    except (OSError, OverflowError, TypeError):
        result["issues"].append("文件缺失、不可读或数值异常")
    result["matched"] = not result["issues"]
    return result
