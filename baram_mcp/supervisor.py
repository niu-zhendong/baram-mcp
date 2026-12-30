"""Optional supervision of one trusted, spawn-compatible ResidentHost callback.

Only the user of this Python API chooses the callback and mailbox. No command,
path, callback or restart controls are accepted from the MCP client.
"""
import multiprocessing
import os
import secrets
import threading

from .native import Refused, require
from .resident import ID, Mailbox, ResidentHost, _health, doc, lock


_BACKOFF = (1, 5, 15)


def _child(root, callback, attempt, stop, interval):
    host = ResidentHost(root, callback)
    host.state['supervisor_attempt'] = attempt
    host.serve(stop, interval)


def _terminal(root, key, session, phases):
    require(isinstance(key, str) and ID.fullmatch(key)
            and isinstance(session, str) and ID.fullmatch(session), '请求或会话编号无效。')
    receipt = doc(root/(key+'.json'))
    require(receipt.get('request_id') == key and receipt.get('session') == session
            and receipt.get('phase') in phases, '上次请求尚未确认结束。')


def _check_slot(root, attempt=None):
    # Called only before an explicit first start or after the owned child exited.
    # Lost heartbeats alone never start another process.
    with lock(root/'client.lock'), lock(root/'owner.lock'):
        require(not any(os.path.lexists(root/name) for name in ('request.json', 'stop.json')),
                '保留待处理指令，未启动宿主。')
        if os.path.lexists(root/'cancel.json'):
            flag = doc(root/'cancel.json')
            _terminal(root, flag.get('request_id'), flag.get('session'), ('cancelled', 'stopped'))
        if attempt is None and not os.path.lexists(root/'host.json'):
            return
        old = doc(root/'host.json')
        health = _health(old)
        require(health != 'invalid' and old.get('phase') in ('idle', 'offline')
                and 'active' in old and old['active'] is None, '上次任务状态需要核查。')
        if attempt is not None:
            require(old.get('supervisor_attempt') == attempt and old['phase'] == 'idle'
                    and health == 'fresh' and isinstance(old.get('probe'), dict)
                    and old['probe'].get('ready') is True, '无法确认异常退出前处于空闲状态。')
        if old.get('last_request') is not None:
            terminal = ('completed', 'stopped', 'cancelled')
            if attempt is None:
                terminal += ('needs_review',)
            _terminal(root, old['last_request'], old['session'], terminal)


class ResidentSupervisor:
    """Run in the foreground. Use a module-level callback and a guarded main.

    The fixed child is started with multiprocessing's spawn context. A normal
    shutdown waits for cooperative cancellation and never kills the callback.
    """
    def __init__(self, root, callback):
        self.root = Mailbox(root).root
        require(callable(callback), '需要本地固定回调。')
        self.callback = callback

    def _watch(self, attempt, stop, interval):
        ctx = multiprocessing.get_context('spawn')
        halt = ctx.Event()
        proc = ctx.Process(target=_child, args=(self.root, self.callback, attempt, halt, interval))
        proc.start()
        try:
            while proc.is_alive() and not stop.is_set():
                proc.join(.25)
        finally:
            if proc.is_alive():
                halt.set()
            proc.join()
            code = proc.exitcode
            proc.close()
        return code

    def serve(self, stop=None, interval=0.5):
        require(0.01 <= interval <= 5, '轮询周期超出范围。')
        stop = stop or threading.Event()
        with lock(self.root/'supervisor.lock'):
            previous = None
            for delay in (*_BACKOFF, None):
                if stop.is_set():
                    return
                _check_slot(self.root, previous)
                attempt = secrets.token_hex(12)
                code = self._watch(attempt, stop, interval)
                if stop.is_set() or code == 0:
                    return
                require(type(code) is int, '无法确认工作进程已退出。')
                _check_slot(self.root, attempt)
                if delay is None:
                    raise Refused('空闲宿主异常退出次数已达上限。')
                if stop.wait(delay):
                    return
                previous = attempt
