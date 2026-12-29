"""Read literal settings from a single-region OpenFOAM export. No expansion or execution."""
from pathlib import Path
import re

from .reader import case_dir, numeric, read, regular


_TOKEN = re.compile(r'\s+|//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|[{};]|[^\s{};"/]+|/', re.S)


def _dictionary(text):
    """Parse only literal blocks and semicolon-terminated values, preserving regex keys."""
    if "\x00" in text or "\ufffd" in text:
        raise ValueError("含二进制或非 UTF-8 内容")
    tokens = []
    pos = 0
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if not match or (match[0] == "/" and text.startswith("/*", pos)):
            raise ValueError("引号或注释未闭合")
        s, pos = match[0], match.end()
        if s.isspace() or s.startswith(("//", "/*")):
            continue
        if "#" in s or "$" in s:
            raise ValueError("含预处理指令或变量，整份字典跳过")
        if len(tokens) >= 50000 or len(s) > 512:
            raise ValueError("字典超出解析限制")
        tokens.append(s)

    def block(depth=0):
        nonlocal i
        if depth > 20:
            raise ValueError("字典嵌套过深")
        data = {}
        while i < len(tokens):
            key = tokens[i]
            i += 1
            if key == "}" and depth:
                return data
            if key == ";":
                continue
            key = key.strip('"')
            if key in ("", "{", "}") or i == len(tokens) or key in data:
                raise ValueError("字典键缺失、重复或格式不支持")
            if tokens[i] == "{":
                i += 1
                data[key] = block(depth + 1)
            else:
                start = i
                while i < len(tokens) and tokens[i] not in (";", "{", "}"):
                    i += 1
                if i == len(tokens) or tokens[i] != ";" or i == start:
                    raise ValueError("字典值或分号缺失")
                data[key] = " ".join(tokens[start:i])
                i += 1
        if depth:
            raise ValueError("字典未闭合")
        return data

    i = 0
    return block()


def _sub(d, key):
    obj = d.get(key)
    return obj if isinstance(obj, dict) else {}


def _value(s):
    if numeric(s):
        return float(s)
    if s.startswith("(") and s.endswith(")"):
        parts = s[1:-1].split()
        return [float(v) if numeric(v) else v.strip('"') for v in parts]
    return s.strip('"')


def _pick(d, names):
    return {k: _value(d[k]) for k in names.split() if isinstance(d.get(k), str)}


def case_settings(project: Path) -> dict:
    """Summarize exported settings without reading a GUI database, logs or result fields."""
    root = case_dir(project)
    sources, warnings = [], []

    def load(name, required=True):
        path = root / name
        if not regular(path):
            if required:
                warnings.append(name + " 缺失或不可读")
            return {}
        try:
            obj = _dictionary(read(path, limit=524288))
        except (OSError, ValueError) as exc:
            warnings.append(name + " 未解析：" + (str(exc) if isinstance(exc, ValueError) else "读取失败"))
            return {}
        sources.append(name)
        return obj

    control = load("system/controlDict")
    schemes = load("system/fvSchemes")
    simple = _sub(load("system/fvSolution"), "SIMPLE")
    decomp = load("system/decomposeParDict", False)
    turb = load("constant/turbulenceProperties", False) or load("constant/momentumTransport", False)
    thermo = load("constant/thermophysicalProperties", False)
    mix = _sub(thermo, "mixture")
    physics = {**_pick(_sub(thermo, "thermoType"), "equationOfState transport"),
               **_pick(_sub(mix, "equationOfState"), "rho"),
               **_pick(_sub(mix, "transport"), "mu Pr"),
               **_pick(_sub(mix, "thermodynamics"), "Cp")}
    op = load("constant/operatingConditions", False).get("operatingPressure")
    if isinstance(op, str):
        match = re.fullmatch(r"(?:operatingPressure )?(?:\[1 -1 -2 0 0 0 0\] )?(\S+)", op)
        if match and numeric(match[1]):
            physics["operatingPressure"] = float(match[1])
        else:
            warnings.append("operatingPressure 量纲或格式不支持")
    gravity = load("constant/g", False)
    if gravity.get("dimensions") == "[0 1 -2 0 0 0 0]" and isinstance(gravity.get("value"), str):
        physics["g"] = _value(gravity["value"])

    monitors = {}
    for name, fn in _sub(control, "functions").items():
        if isinstance(fn, dict) and fn.get("type") == "forceCoeffs":
            monitors[name] = _pick(fn, "patches coefficients enabled dragDir liftDir pitchAxis "
                                   "CofR Aref lRef rho rhoInf magUInf pRef writeControl writeInterval")
    thresholds = {}
    for key, v in _sub(simple, "residualControl").items():
        thresholds[key] = _pick(v, "tolerance relTol") if isinstance(v, dict) else _value(v)

    boundaries = {}
    initial = "0" if regular(root / "0/U") else "processor0/0"
    for field in ("U", "p_rgh", "p", "k", "omega", "epsilon"):
        obj = load(f"{initial}/{field}", False)
        bc = {}
        for key, rule in _sub(obj, "boundaryField").items():
            if not isinstance(rule, dict) or rule.get("type") == "processor":
                continue
            entry = _pick(rule, "type")
            for k in ("value", "p0", "turbIntensity", "viscosityRatio"):
                val = rule.get(k)
                if isinstance(val, str) and val.startswith(("uniform ", "constant ")):
                    entry[k] = _value(val.split(" ", 1)[1])
            bc[key] = entry
        if bc:
            boundaries[field] = bc

    result = {
        "case": project.name, "sources": sources, "warnings": warnings,
        "application": _pick(control, "application").get("application"),
        "control": _pick(control, "startFrom startTime stopAt endTime deltaT writeControl writeInterval"),
        "time_scheme": _pick(_sub(schemes, "ddtSchemes"), "default").get("default"),
        "parallel": _pick(decomp, "numberOfSubdomains method"),
        "simple": _pick(simple, "consistent nNonOrthogonalCorrectors solveFlow solveEnergy solveSpecies"),
        "simple_residual_control": thresholds,
        "turbulence": {**_pick(turb, "simulationType"), **{
            k: _pick(turb[k], "model RASModel LESModel turbulence")
            for k in ("RAS", "LES") if _sub(turb, k)}},
        "physical": physics, "force_coeffs": monitors,
        "units_si": {"rho": "kg/m³", "rhoInf": "kg/m³", "mu": "Pa·s", "Cp": "J/(kg·K)",
                     "Pr": "1", "g": "m/s²", "operatingPressure": "Pa", "pRef": "Pa",
                     "lRef": "m", "Aref": "m²", "CofR": "m", "magUInf": "m/s",
                     "dragDir": "1", "liftDir": "1", "pitchAxis": "1"},
        "initial_boundaries": boundaries, "initial_source": initial if boundaries else None,
        "note": "仅列单区域导出字典的显式设置。物理量单位按常规 SI 解释，方向沿求解器坐标轴。"
                "未推导缺省轴、工况或收敛性。physical.Cp 为定压比热，forceCoeffs 的 rho 可为场名。"
                "初始边界仅读所示目录的类型与均匀值，分区 0 不能代表全部分区。"
    }
    if len(str(result)) > 64000:
        raise ValueError("设置摘要过大")
    return result
