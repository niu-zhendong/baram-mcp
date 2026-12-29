"""Synthetic local protocol only; no case is computed."""
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest

from baram_mcp.native import Refused
from baram_mcp.resident import Mailbox, ResidentHost, grid, save
from baram_mcp.server import parse


class ResidentTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base=Path(tmp.name).resolve()
        self.bus=base/'mail'
        self.bus.mkdir()
        self.mail=Mailbox(self.bus)
        case=base/'case'
        (case/'system').mkdir(parents=True)
        (case/'system/controlDict').write_text('application test;')
        self.session=parse(['--case',str(case),'--resident-root',str(self.bus)])
        self.session.dispatch(dict(jsonrpc='2.0',id=1,method='initialize',params={'protocolVersion':'2025-06-18'}))
        self.session.dispatch(dict(jsonrpc='2.0',method='notifications/initialized'))

    def call(self,name,**kw):
        return self.session.dispatch(dict(jsonrpc='2.0',id=2,method='tools/call',
                                     params=dict(name='resident_'+name,arguments=kw)))

    def wait(self,condition):
        start=time.monotonic()
        while not condition():
            self.assertLess(time.monotonic()-start,6)
            time.sleep(.02)

    def host(self,callback):
        worker=ResidentHost(self.bus,callback)
        event=threading.Event()
        t=threading.Thread(target=worker.serve,args=(event,.04),daemon=True)
        t.start()
        def close():
            event.set()
            t.join(3)
            self.assertFalse(t.is_alive())
        self.addCleanup(close)
        self.wait(lambda:self.mail.status()['ready'])

    def test_scope(self):
        self.assertFalse(self.mail.status()['online'])
        self.assertEqual(list(self.bus.iterdir()),[])
        self.assertIn('error',self.call('result',request_id='../bad'))
        for extra in ({'confirm':False},{'confirm':1},{'path':'x'},{'cmd':'x'},{'angles':[True]}):
            params=dict(angles=[1],speeds=[20],confirm=True)
            params.update(extra)
            self.assertIn('error',self.call('submit',**params))
        with self.assertRaises(Refused):
            self.mail.submit([0],[10],True)
        for angles in ([], [1,1], [1.2345], [16],list(range(7))):
            with self.assertRaises(Refused):
                grid(angles,[10,20])

    def test_queue(self):
        runs=[]
        def simulate(a,v,stop):
            runs.append((a,v))
            return dict(ok=True,solver_converged=True,directory='not-exported')
        self.host(simulate)
        status=self.call('status')['result']['structuredContent']
        self.assertNotIn('session',status)
        ident=self.call('submit',angles=[0,3],speeds=[10,20],confirm=True)['result']['structuredContent']['request_id']
        self.wait(lambda:self.mail.receipt(ident)['phase']=='completed')
        data=self.call('result',request_id=ident)['result']['structuredContent']
        self.assertEqual(runs,[(0,10),(3,10),(0,20),(3,20)])
        self.assertEqual(len(data['points']),4)
        self.assertNotIn('not-exported',str(data))
        self.assertNotIn('session',data)

    def test_cancel(self):
        entered=threading.Event()
        def simulate(a,v,stop):
            entered.set()
            self.wait(stop)
            return {}
        self.host(simulate)
        ident=self.mail.submit([0,1],[12],True)['request_id']
        self.assertTrue(entered.wait(5))
        result=self.call('cancel',request_id=ident,confirm=True)['result']['structuredContent']
        self.assertFalse(result['stopped'])
        self.wait(lambda:self.mail.receipt(ident)['phase']=='stopped')

    def test_replay(self):
        msg=dict(request_id='a'*24,session='b'*24,timestamp=time.time(),angles=[0],speeds=[10])
        for params in (dict(msg,session='stale'),dict(msg,timestamp=0),dict(msg,path='test')):
            with self.assertRaises(Refused):
                self.mail.decode(params,msg['session'])
        save(self.bus/(msg['request_id']+'.json'),msg)
        with self.assertRaises(Refused):
            self.mail.decode(msg,msg['session'])
