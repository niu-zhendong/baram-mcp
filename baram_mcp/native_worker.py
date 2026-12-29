"""Internal worker. Only run by native_host.ps1, never from project directories."""
import json
import os
import sys
from pathlib import Path

ROOT = Path(r'C:\Program Files\BARAM')
sys.dont_write_bytecode = True
sys.frozen = True
sys.frozen_dir = str(ROOT)
sys.executable = str(ROOT / 'BaramFlow.exe')
_handles = [os.add_dll_directory(str(ROOT / p)) for p in
            ('.', 'lib', 'lib/vtkmodules', 'lib/h5py', 'lib/numpy.libs', 'lib/PySide6')]


def fields(case, step):
    import numpy as np
    from vtkmodules.vtkIOParallel import vtkPOpenFOAMReader
    from vtkmodules.util.numpy_support import vtk_to_numpy
    from vtkmodules.vtkCommonCore import vtkCommand
    reader = vtkPOpenFOAMReader()
    errors = []
    reader.AddObserver(vtkCommand.ErrorEvent, lambda *_: errors.append(True))
    reader.SetFileName(str(case / 'case.foam'))
    reader.SetCaseType(reader.DECOMPOSED_CASE)
    reader.SetUse64BitLabels(False)
    reader.SetUse64BitFloats(True)
    reader.UpdateInformation()
    ts = reader.GetTimeValues()
    times = [ts.GetValue(i) for i in range(ts.GetNumberOfValues())] if ts else []
    if step not in times:
        raise ValueError('time_unavailable')
    reader.EnableAllCellArrays()
    reader.DisableAllPatchArrays()
    reader.SetPatchArrayStatus('internalMesh', 1)
    reader.UpdateTimeStep(step)
    mesh = reader.GetOutput().GetBlock(0)
    if errors or not mesh or not mesh.IsA('vtkUnstructuredGrid') or not mesh.GetNumberOfCells():
        raise ValueError('incomplete_single_region_mesh')
    count = mesh.GetNumberOfCells()
    data = {}
    for key in ('U', 'p', 'k', 'omega', 'p_rgh', 'rho', 'T', 'nut', 'massImbalance'):
        array = mesh.GetCellData().GetArray(key)
        if array is None:
            continue
        values = vtk_to_numpy(array)
        if len(values) != count or not np.isfinite(values).all():
            raise ValueError('invalid_field')
        if key == 'U':
            if values.ndim != 2 or values.shape[1] != 3:
                raise ValueError('invalid_velocity')
            values = np.linalg.norm(values.astype('float64'), axis=1)
        data[key] = {'min': float(values.min()), 'max': float(values.max())}
    if not {'U', 'p', 'p_rgh', 'k', 'omega'} <= set(data):
        raise ValueError('missing_field')
    return {'source': 'BARAM 26.3.0 / vtkPOpenFOAMReader', 'time': step,
            'available_tail': times[-20:], 'cells': count, 'ranges': data,
            'note': 'U 为速度模。范围取自内部单元，VTK 读回精度可能低于原始场。'}


def config(project):
    from baramFlow.coredb.filedb import FileDB
    from baramFlow.openfoam.file_system import FileSystem
    from baramFlow.openfoam.system.fv_solution import FvSolution
    from baramFlow.openfoam.system.control_dict import ControlDict
    db = FileDB(project)
    cfg = db.loadCoreDB()
    case = project / 'case'
    FileSystem.setCaseRoot(case)
    paths = {k: '/numericalConditions/convergenceCriteria/' + k + '/absolute'
             for k in ('pressure', 'momentum', 'turbulence')}
    steady = cfg.getValue('/general/timeTransient') == 'false'
    ctl = ControlDict()
    ctl.build()
    run = ctl.asDict()
    fv = FvSolution('')
    fv.build()
    residual = fv.asDict().get('SIMPLE', {}).get('residualControl', {})
    monitors = {k: {a: v[a] for a in ('patches', 'Aref', 'lRef', 'CofR', 'dragDir',
                 'liftDir', 'magUInf', 'rhoInf', 'rho', 'coefficients', 'pitchAxis', 'pRef') if a in v}
                for k, v in run.get('functions', {}).items() if v.get('type') == 'forceCoeffs'}
    return {'source': 'BaramFlow 26.3.0 FileDB / configuration.h5', 'steady': steady,
            'application': run['application'], 'start_from': run['startFrom'],
            'end_time': float(run['endTime']), 'boundaries': cfg.getBoundaryConditions(''),
            'absolute': {k: float(cfg.getValue(p)) for k, p in paths.items()},
            'force_monitors': monitors, 'simple': residual}


def main():
    job = json.loads(os.environ.pop('BARAM_MCP_JOB'))
    p = Path(job['project'])
    if job['mode'] == 'fields':
        return fields(p, job['step'])
    if job['mode'] == 'config':
        return config(p)
    raise ValueError('unknown_job')


try:
    payload = main()
    print('BARAM_DATA ' + json.dumps(payload, ensure_ascii=True, allow_nan=False), flush=True)
except Exception as exc:
    print('BARAM_ERROR ' + type(exc).__name__ + ' ' + str(exc)[:160], file=sys.stderr)
    raise
