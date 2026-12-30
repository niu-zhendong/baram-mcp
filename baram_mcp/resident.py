"""Local, single-account, single-slot batch mailbox. No ports or command strings."""
from contextlib import contextmanager
from pathlib import Path
import json
import math
import os
import re
import secrets
import time
import tempfile
import threading

from .native import require, Refused
from .reader import folder, read, regular

ID = re.compile(r'[a-f0-9]{24}')
VERSION = 1
HEARTBEAT_TIMEOUT = 35
ANGLE_RANGE = (-10, 15)
SPEED_RANGE = (5, 40)
MAX_POINTS = 12


class _Busy(Refused):
    """Distinguish OS lock contention from a malformed lock file."""


def _transient(exc):
    # On Windows a reader can briefly prevent replacement of the previous record.
    return getattr(exc, 'winerror', None) in (5, 32, 33)


def save(path, obj):
    require(folder(path.parent) and (not os.path.lexists(path) or regular(path)), '记录路径无效。')
    encoded=json.dumps(obj,ensure_ascii=False,allow_nan=False,indent=2).encode()
    require(len(encoded)<=98304, '记录过大。')
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            stream.write(encoded)
        for delay in (.015, .035, .08, .15, .30, .50, None):
            try:
                os.replace(tmp, path)
                return
            except OSError as exc:
                if delay is None or not _transient(exc):
                    raise
                time.sleep(delay)
    finally:
        tmp.unlink(missing_ok=True)


def doc(path):
    def unique(pairs):
        out = dict(pairs)
        require(len(out)==len(pairs),'记录出现重复字段。')
        return out
    try:
        data=json.loads(read(path,98304),object_pairs_hook=unique)
        require(type(data) is dict,'不是对象。')
        return data
    except (OSError,ValueError,RecursionError):
        raise Refused('本机记录不存在、不可读或格式错误。') from None


@contextmanager
def lock(path, *, check=False):
    """A status check never creates or changes a lock file."""
    if check or os.path.lexists(path):
        require(regular(path),'互斥文件异常。')
    with path.open('rb' if check else 'a+b') as stream:
        stream.seek(0)
        if os.name=='nt':
            import msvcrt
            def take():
                msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
            def release():
                msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
        else:
            import fcntl
            def take():
                fcntl.flock(stream, (fcntl.LOCK_SH if check else fcntl.LOCK_EX) | fcntl.LOCK_NB)
            def release():
                fcntl.flock(stream,fcntl.LOCK_UN)
        try:
            take()
        except (BlockingIOError,PermissionError):
            raise _Busy('本机服务或请求槽已被占用。') from None
        try:
            yield
        finally:
            release()


def grid(angles,speeds):
    for vals,lo,hi in ((angles, *ANGLE_RANGE), (speeds, *SPEED_RANGE)):
        require(type(vals) is list and 1 <= len(vals) <= MAX_POINTS and
                all(type(x) in (int,float) and lo<=x<=hi and round(x,3)==x for x in vals)
                and len(set(vals))==len(vals),'工况超出范围、重复或精度超过三位小数。')
    require(len(angles) * len(speeds) <= MAX_POINTS, f'单次最多 {MAX_POINTS} 个工况。')
    return dict(angles=[float(a) for a in angles],speeds=[float(v) for v in speeds])


def _health(data):
    """Validate a recorded session before checking ownership of its lock."""
    stamp = data.get('timestamp')
    if (type(data.get('version')) is not int or data['version'] != VERSION
            or not isinstance(data.get('session'), str) or not ID.fullmatch(data['session'])
            or not isinstance(data.get('phase'), str) or type(stamp) not in (int, float)
            or (type(stamp) is float and not math.isfinite(stamp))):
        return 'invalid'
    if data['phase'] == 'offline':
        return 'offline'
    now = time.time()
    return 'fresh' if now - HEARTBEAT_TIMEOUT <= stamp <= now + 2 else 'stale'


class Mailbox:
    def __init__(self,root):
        self.root=Path(root)
        require(self.root.is_absolute() and folder(self.root) and '..' not in self.root.parts
                and not str(self.root).startswith(('//','\\\\')),'需要本机专用目录。')

    def _status(self):
        path=self.root/'host.json'
        if not os.path.lexists(path):
            return dict(online=False, ready=False, phase='not_started', health='not_started')
        try:
            data = doc(path)
        except Refused:
            data = {}
        health = _health(data)
        if health == 'invalid':
            return dict(online=False, ready=False, phase='invalid', health=health)
        if health == 'fresh':
            health = 'unowned'
            try:
                with lock(self.root/'owner.lock', check=True):
                    pass
            except _Busy:
                health = 'online'
            except (Refused, OSError):
                pass
        online = health == 'online'
        ready = (online and data['phase'] == 'idle' and data.get('active') is None
                 and isinstance(data.get('probe'), dict) and data['probe'].get('ready') is True
                 and not os.path.lexists(self.root/'request.json'))
        data.update(online=online, ready=ready, health=health)
        return data

    def status(self):
        # Keep host secrets, file names and raw environment diagnostics out of MCP.
        data=self._status()
        fields=('online','ready','phase','version','active','last_request','timestamp','login_start',
                'health','heartbeat_delays')
        return {k:data[k] for k in fields if k in data and type(data[k]) in (str,int,float,bool,type(None))}

    def submit(self,angles,speeds,confirm):
        require(confirm is True,'提交需要明确确认。')
        args=grid(angles,speeds)
        with lock(self.root/'client.lock'):
            host=self._status()
            require(host['ready'],'常驻端未就绪或已有工况，未提交。')
            ident=secrets.token_hex(12)
            request=dict(request_id=ident,session=host['session'],timestamp=time.time(),**args)
            save(self.root/'request.json',request)
            return dict(request_id=ident,accepted_by_client=True,count=len(angles)*len(speeds),
                        note='已放入本机请求槽，须读取服务回执核对是否启动。')

    def receipt(self,request_id):
        require(isinstance(request_id,str) and ID.fullmatch(request_id),'请求编号不正确。')
        path=self.root/(request_id+'.json')
        if not regular(path):
            return dict(request_id=request_id,phase='unacknowledged')
        result=doc(path)
        require(result.get('request_id')==request_id,'回执编号不匹配。')
        keys=('request_id','phase','submitted','updated','count','step','error_type')
        out={k:result[k] for k in keys if k in result and type(result[k]) in (str,int,float,bool,type(None))}
        if isinstance(result.get('points'),list):
            out['points']=[]
            for p in result['points'][:MAX_POINTS]:
                if not isinstance(p,dict):
                    continue
                row={k:p[k] for k in ('state','last_step','solver_converged','angle','speed')
                     if k in p and type(p[k]) in (int,float,str,bool)}
                if isinstance(p.get('coefficients'),dict):
                    row['coefficients']={k:v for k,v in p['coefficients'].items()
                                         if k in ('Cl','Cd','CmPitch') and type(v) in (float,int)}
                out['points'].append(row)
        return out

    def cancel(self,request_id,confirm):
        require(confirm is True and isinstance(request_id,str) and ID.fullmatch(request_id),'请求无效。')
        with lock(self.root/'client.lock'):
            host=self._status()
            require(host['online'] and host.get('phase') in ('accepted', 'running')
                    and host.get('active')==request_id,'只允许停止当前运行的请求。')
            save(self.root/'cancel.json',dict(session=host['session'],request_id=request_id))
        return dict(requested=True,request_id=request_id,stopped=False)

    def decode(self,payload,session):
        require(type(payload) is dict and set(payload)=={'request_id','session','timestamp','angles','speeds'} and
                payload['session']==session and type(payload['request_id']) is str and
                ID.fullmatch(payload['request_id']) and type(payload['timestamp']) in (int,float)
                and -2<=time.time()-payload['timestamp']<60,'请求过期或内容不符合本机协议。')
        require(not os.path.lexists(self.root/(payload['request_id']+'.json')),'重复请求已拒绝。')
        return grid(payload['angles'],payload['speeds'])


class ResidentHost:
    """One local host and one fixed, trusted callback. Only numerical parameters cross the mailbox."""
    def __init__(self, root, callback):
        self.mail = Mailbox(root)
        self.root = self.mail.root
        require(callable(callback), '需要本地固定回调。')
        self.callback = callback
        self.session = secrets.token_hex(12)
        self.guard = threading.Lock()
        self.heartbeat_stop = threading.Event()
        self.heartbeat_error = None
        self.state = dict(phase='idle',active=None,session=self.session,version=VERSION,probe={'ready':True})

    def _update(self, **kw):
        with self.guard:
            updated = dict(self.state, **kw, timestamp=time.time())
            save(self.root/'host.json', updated)
            self.state = updated

    def _pulse(self):
        # Only a periodic pulse may be skipped. A failed transition must propagate.
        try:
            self._update()
        except OSError as exc:
            if not _transient(exc):
                raise
            with self.guard:
                self.state['heartbeat_delays'] = self.state.get('heartbeat_delays', 0) + 1

    def _heart(self):
        try:
            while not self.heartbeat_stop.wait(10):
                self._pulse()
        except Exception as exc:
            self.heartbeat_error = exc

    def _accept(self, stop):
        slot = self.root/'request.json'
        if not regular(slot):
            return
        try:
            msg = doc(slot)
            args = self.mail.decode(msg,self.session)
            ident = msg['request_id']
            received = self.root/('received_'+ident+'.json')
            require(not os.path.lexists(received),'拒绝重复任务。')
        except Refused:
            slot.rename(self.root/('ignored_'+secrets.token_hex(12)+'.json'))
            return
        self._update(phase='accepted', active=ident, last_request=ident)
        slot.rename(received)
        record = dict(request_id=ident,session=self.session,submitted=msg['timestamp'],params=args)
        def write(phase, **fields):
            record.update(fields,phase=phase,updated=time.time())
            save(self.root/(ident+'.json'),record)
            self._update(phase=phase)
        def cancelled():
            target = self.root/'cancel.json'
            return (self.heartbeat_error is not None or stop.is_set()
                    or (regular(target) and doc(target)==dict(session=self.session,request_id=ident)))
        def interrupted(phase):
            if self.heartbeat_error is not None:
                write('needs_review', points=points, error_type='HeartbeatError')
            else:
                write(phase, points=points)
        points = []
        try:
            write('running', count=len(args['angles'])*len(args['speeds']))
            for speed in args['speeds']:
                for angle in args['angles']:
                    if cancelled():
                        interrupted('cancelled')
                        return
                    result = self.callback(angle, speed, cancelled)
                    if cancelled():
                        interrupted('stopped')
                        return
                    require(isinstance(result,dict),'回调应返回对象。')
                    approved = {}
                    if type(result.get('last_step')) is int:
                        approved['last_step']=result['last_step']
                    if type(result.get('solver_converged')) is bool:
                        approved['solver_converged']=result['solver_converged']
                    if isinstance(result.get('coefficients'),dict):
                        approved['coefficients']={k:v for k,v in result['coefficients'].items()
                                                  if k in ('Cl','Cd','CmPitch') and type(v) in (int,float)}
                    state='completed' if result.get('ok') is True and result.get('solver_converged') is True else 'needs_review'
                    point=dict(angle=angle,speed=speed,state=state,**approved)
                    json.dumps(point, allow_nan=False)
                    points.append(point)
                    if state!='completed':
                        write('needs_review',points=points)
                        return
                    write('running',points=points)
            write('completed',points=points)
        except Exception as exc:
            record.pop('points',None)
            kind = 'HeartbeatError' if self.heartbeat_error is not None else type(exc).__name__
            write('needs_review',error_type=kind)
        finally:
            if self.heartbeat_error is None:
                self._update(phase='idle',active=None)

    def serve(self, stop=None, interval=0.5):
        """Call once in a trusted host process. The callback should poll cancelled during each solve."""
        stop = stop or threading.Event()
        require(0.01<=interval<=5,'轮询周期超出范围。')
        with lock(self.root/'owner.lock'):
            require(not self.heartbeat_stop.is_set(), '宿主已退出，请新建实例。')
            self._update()
            heartbeat = threading.Thread(target=self._heart,daemon=True)
            heartbeat.start()
            try:
                while not stop.wait(interval):
                    if self.heartbeat_error is not None:
                        raise self.heartbeat_error
                    self._accept(stop)
            finally:
                self.heartbeat_stop.set()
                heartbeat.join()
                self._update(phase='offline',active=None)
