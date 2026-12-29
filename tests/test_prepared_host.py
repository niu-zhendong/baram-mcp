"""Synthetic cases only. No solver, filesystem outside a temporary directory or actual MPI."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch, Mock
from examples import prepared_host as h


class Prepared(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name).resolve()
        self.src=self.base/'inputs/a0_v10'
        self.dest=self.base/'out'
        self.dest.mkdir()
        (self.src/'system').mkdir(parents=True)
        self.ctl=self.src/'system/controlDict'
        self.ctl.write_bytes(b'stopAt endTime;\n')
        self.index,self.pin=h.inventory(self.src.parent)
        self.run=h.callback(self.index,self.dest)

    def test_pinning(self):
        self.ctl.write_bytes(b'stopAt writeNow;\n')
        self.assertNotEqual(h.inventory(self.src.parent)[1],self.pin)
        with patch.object(h.subprocess,'Popen') as p:
            for ang in (0,1):
                with self.assertRaises(h.Refused):
                    self.run(ang,10,lambda:False)
            p.assert_not_called()

    def test_reject_dynamic(self):
        for data in ('#include "foo"\n','libs (other);','type codedFixedValue;'):
            self.ctl.write_text(data)
            with self.assertRaises(h.Refused):
                h.literal(self.ctl,True)
        (self.src/'run.cmd').touch()
        with self.assertRaises(h.Refused):
            h.inventory(self.src.parent)

    def test_cancel_copies_only(self):
        proc=Mock(returncode=0)
        proc.poll.side_effect=[None,0]
        with patch.object(h.subprocess,'Popen',return_value=proc) as popen, \
                patch.object(h.subprocess,'CREATE_NO_WINDOW',0,create=True), \
                patch.object(h,'check_case'):
            self.run(0,10,Mock(side_effect=[False,True]))
            self.assertEqual(popen.call_args.args[0],[str(h.MPI),'-n','8',str(h.SOLVER),'-parallel'])
            self.assertFalse(popen.call_args.kwargs['shell'])
            self.assertEqual(self.ctl.read_bytes(),b'stopAt endTime;\n')
            self.assertEqual((popen.call_args.kwargs['cwd']/'system/controlDict').read_bytes(),
                             b'stopAt writeNow;\n')

    def test_verify(self):
        audit=dict(run_verified=True,solver_reported_convergence=True,start_time=0,n_procs=8,
                   processor_count=8,new_steps=21,latest_time=21)
        load=dict(matched=True,segment=0,time=21,reported={'Cl':.2})
        log=dict(normal_end=True,latest_complete_step=21)
        with patch.object(h,'restart_audit',return_value=audit),patch.object(h,'run_progress',return_value=log),\
                patch.object(h,'crosscheck_loads',return_value=load):
            self.assertTrue(h.verified(self.dest)['ok'])
            for record,key,bad in ((audit,'solver_reported_convergence',False),(log,'normal_end',False),
                                   (load,'matched',False),(load,'time',20)):
                with patch.dict(record,{key:bad}),self.assertRaises(h.Refused):
                    h.verified(self.dest)
