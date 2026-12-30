"""Host a reviewed set of prepared Windows BARAM cases. No arbitrary executable or path over MCP.

Run from the repository root. Input subfolders are named a<angle>_v<speed>, e.g. a-2_v10.
Review each trusted, fixed template before pinning the digest. Do not use shared writable folders.

python -m examples.prepared_host --inputs D:/CFD/input --inspect
python -m examples.prepared_host --inputs D:/CFD/input --sha256 DIGEST --output D:/CFD/results --resident-root D:/CFD/mail
"""
import argparse
from functools import partial
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile

from baram_mcp.loads import crosscheck_loads
from baram_mcp.native import Refused, copy_digest, require, scan
from baram_mcp.progress import run_progress
from baram_mcp.reader import folder, read
from baram_mcp.resident import ResidentHost, grid, save
from baram_mcp.restart import restart_audit
from baram_mcp.runtime import MPI, SOLVER, environment, probe
from baram_mcp.settings import _dictionary, _value
from baram_mcp.supervisor import ResidentSupervisor

NAME = re.compile(r'a(-?\d{1,2}(?:\.\d{1,3})?)_v(\d{1,2}(?:\.\d{1,3})?)')
MESH = re.compile(r'(?:processor[0-7]/)?constant/polyMesh/(?:boundary|faces|neighbour|owner|points|'
                  r'(?:boundary|cell|face|point)ProcAddressing)')
INPUT = re.compile(r'system/(?:controlDict|decomposeParDict|fvSchemes|fvSolution)|'
                   r'constant/(?:g|operatingConditions|thermophysicalProperties|turbulenceProperties)|'
                   r'processor[0-7]/0/(?:boundaryFields/)?(?:alphat|k|nut|omega|p|p_rgh|T|U|Umag)')
STOP = re.compile(rb'(?m)^stopAt[ \t]+endTime[ \t]*;')


def directory(path):
    require(path.is_absolute() and '..' not in path.parts and not str(path).startswith(('//','\\\\'))
            and folder(path), 'Expected an existing local directory without links.')


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def inventory(base):
    directory(base)
    index = {}
    for src in base.iterdir():
        match = NAME.fullmatch(src.name)
        require(match and folder(src), 'Input must contain only a<angle>_v<speed> directories.')
        a, v = map(float, match.groups())
        grid([a],[v])
        require((a,v) not in index, 'Duplicate condition.')
        keys = scan(src)
        require(keys and all(MESH.fullmatch(k) or INPUT.fullmatch(k) or k=='case.foam' for k in keys),
                'Unsupported file or nonzero time directory.')
        index[a,v] = (src, {k:copy_digest(src/k) for k in keys})
    require(index, 'No prepared inputs.')
    return index, digest({p.name:files for p,files in index.values()})


def literal(path, allow_libs=False):
    text = read(path, 2 << 20)
    require(not re.search(r'(?i)[#$]|\b(?:coded\w*|code\w*|functionObjectLibs|dll|systemCall)\b', text),
            'No macros or executable dictionary entries are allowed.')
    cfg = _dictionary(text)
    def check(d, scope=()):
        for key, value in d.items():
            if key.lower()=='libs':
                require(allow_libs and len(scope)==2 and scope[0]=='functions'
                        and _value(value) in (['forces'],['utilityFunctionObjects']),
                        'Unsupported libraries.')
            if isinstance(value,dict):
                check(value, scope+(key,))
    check(cfg)
    return cfg


def partition_count(case):
    """Use only the pinned dictionary and the exact local partition set."""
    count = literal(case / 'system/decomposeParDict').get('numberOfSubdomains')
    require(isinstance(count, str) and re.fullmatch(r'[2-8]', count),
            'Only 2 to 8 prepared partitions are supported.')
    expected = {f'processor{i}' for i in range(int(count))}
    actual = {p.name for p in case.iterdir() if p.name.startswith('processor')}
    require(actual == expected and all(folder(case / name) for name in expected),
            'Partition directories disagree with numberOfSubdomains.')
    return int(count)


def check_case(case, angle, speed):
    for key in scan(case):
        if INPUT.fullmatch(key) and key!='system/controlDict':
            literal(case/key)
    ctl = literal(case/'system/controlDict',True)
    require(ctl.get('application')=='buoyantSimpleNFoam' and ctl.get('startFrom')=='latestTime'
            and ctl.get('startTime')=='0' and ctl.get('stopAt')=='endTime'
            and ctl.get('runTimeModifiable')=='yes' and ctl.get('deltaT')=='1'
            and 1<=int(ctl['endTime'])<=100000,
            'Expected a modifiable steady case starting at zero.')
    ranks = partition_count(case)
    require(len(STOP.findall((case/'system/controlDict').read_bytes()))==1, 'No unique stop directive.')
    funcs = list(ctl['functions'].values())
    require(sorted(f['type'] for f in funcs)==['forceCoeffs','forces','solverInfo'],
            'Expected a single force pair and solverInfo.')
    coeff = next(f for f in funcs if f['type']=='forceCoeffs')
    axis = (math.cos(math.radians(angle)), math.sin(math.radians(angle)), 0.)
    def matches(x,y):
        return len(x)==3 and all(math.isclose(i,j,rel_tol=1e-5,abs_tol=1e-7) for i,j in zip(x,y))
    require(math.isclose(float(coeff['magUInf']),speed,rel_tol=1e-6)
            and matches(_value(coeff['dragDir']),axis)
            and matches(_value(coeff['liftDir']),(-axis[1],axis[0],0.)), 'Force axes disagree.')
    for i in range(ranks):
        part=case/f'processor{i}'
        u=literal(part/'0/U')
        val=u['internalField']
        require(val.startswith('uniform ') and matches(_value(val[8:]),[speed*k for k in axis])
                and all((part/'constant/polyMesh'/f).is_file() for f in ('points','boundary','faces','owner','neighbour'))
                and all((part/'0'/f).is_file() for f in ('k','omega','p','p_rgh','T','nut')),
                'Initial fields, mesh or speed disagree with the template.')
    return ranks


def write_now(case, pin):
    path=case/'system/controlDict'
    raw=path.read_bytes()
    require(copy_digest(path)==hashlib.sha256(raw).hexdigest()==pin, 'Control dictionary changed.')
    changed,n=STOP.subn(b'stopAt writeNow;',raw)
    require(n==1,'Cannot request a clean stop.')
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        tmp=Path(f.name)
        f.write(changed)
    try:
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)


def verified(case, ranks):
    audit=restart_audit(case)
    log=run_progress(case)
    loads=crosscheck_loads(case)
    step=log.get('latest_complete_step')
    require(audit.get('run_verified') and audit.get('solver_reported_convergence')
            and audit.get('start_time')==0 and audit.get('n_procs')==audit.get('processor_count')==ranks
            and log.get('normal_end') and step and step==audit.get('new_steps')==audit.get('latest_time')
            and loads.get('matched') and loads.get('segment')==0 and loads.get('time')==step,
            'Incomplete result, non-convergence or load mismatch.')
    return dict(ok=True, solver_converged=True, last_step=step, coefficients=loads['reported'])


def callback(index, output):
    """Bind the reviewed local inputs without a closure, for spawn compatibility."""
    return partial(_solve, index, output)


def _solve(index, output, angle, speed, cancelled):
    require((angle,speed) in index, 'No reviewed input for these parameters.')
    src,pins=index[angle,speed]
    directory(output)
    case=output/(src.name+'_'+secrets.token_hex(8))
    case.mkdir(exist_ok=False)
    for key,expected in pins.items():
        require(copy_digest(src/key,case/key)==expected,'Source changed after review.')
    ranks = check_case(case,angle,speed)
    require({k:copy_digest(case/k) for k in scan(case)}==pins, 'Staged input changed.')
    if cancelled():
        return {}
    sent=False
    with (case/'stdout.log').open('xb') as out, (case/'stderr.log').open('xb') as err:
        proc=subprocess.Popen([str(MPI),'-n',str(ranks),str(SOLVER),'-parallel'],cwd=case,env=environment(),
                              stdin=subprocess.DEVNULL,stdout=out,stderr=err,shell=False,
                              creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        while proc.poll() is None:
            if not sent and cancelled():
                sent=True
                write_now(case,pins['system/controlDict'])
            try:
                proc.wait(timeout=.5)
            except subprocess.TimeoutExpired:
                pass
    finally:
        proc.wait()
    if sent:
        return {}
    require(proc.returncode==0,'Solver failed.')
    result=verified(case, ranks)
    save(case/'validation.json',dict(result,input_sha256=digest(pins),angle=angle,speed=speed))
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--inputs',type=Path,required=True)
    p.add_argument('--output',type=Path)
    p.add_argument('--resident-root',type=Path)
    p.add_argument('--supervise', action='store_true',
                   help='Supervise idle host exits only. Never replay pending or active work.')
    mode=p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--inspect',action='store_true')
    mode.add_argument('--sha256')
    args=p.parse_args()
    if args.inspect and args.supervise:
        p.error('--supervise requires --sha256')
    index,pin=inventory(args.inputs)
    if args.inspect:
        for (angle,speed),(case,files) in sorted(index.items()):
            check_case(case,angle,speed)
            print(case.name,digest(files))
        print('SHA256',pin)
        return
    require(os.name=='nt' and pin==args.sha256 and args.output and args.resident_root,
            'Windows, matching SHA256, output and resident root are required.')
    dirs=(args.inputs,args.output,args.resident_root)
    for path in dirs:
        directory(path)
    for path in dirs:
        require(sum(path.resolve().is_relative_to(d.resolve()) for d in dirs)==1,'Directories overlap.')
    require(probe().get('ready'),'BARAM 26.3.0 launch diagnostics failed.')
    host = ResidentSupervisor if args.supervise else ResidentHost
    host(args.resident_root, callback(index, args.output)).serve()


if __name__=='__main__':
    try:
        main()
    except (OSError,Refused,KeyError,TypeError,ValueError) as exc:
        raise SystemExit(str(exc)) from None
