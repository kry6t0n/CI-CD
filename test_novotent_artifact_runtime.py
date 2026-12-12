"""Opt-in Windows/Excel test of the packaged UI with the real copied backend.

Uses the existing isolated laptop harness and disposable PostgreSQL only.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import urllib.request
import zipfile

from deploykit import Pilot, write_json
from novotent_release import verify
from real_projects import RealProject, ROOT, free_port, request


class PackagedNovotent(RealProject):
    def __init__(self,sources,artifact):
        self.artifact=artifact
        self.manifest=verify(artifact)
        super().__init__('novotent',sources)

    def prepare(self):
        super().prepare()
        with zipfile.ZipFile(self.artifact) as archive:
            for destination in (self.runtime,self.root/'releases/old/application',self.root/'incoming/new/application'):
                for name in self.manifest['files']:
                    target=destination/name
                    target.parent.mkdir(parents=True,exist_ok=True)
                    target.write_bytes(archive.read(name))
                verify(self.artifact,destination)

    def set_front(self,release):
        instance=self.instances[release]
        previous=[]
        if self.pointer.exists():
            current=json.loads(self.pointer.read_text(encoding='utf-8'))
            if current['build']!=str(instance['runtime']/'build'):previous=[current['build']]
        write_json(self.pointer,{'commit':self.manifest['commit'],'build':str(instance['runtime']/'build'),
                   'backendPort':int(instance['base'].rsplit(':',1)[1]),'previousBuilds':previous,'paused':self.paused})

    def start_front(self):
        self.pointer=self.root/'frontend.json'
        self.set_front(self.active)
        self.front_port=free_port()
        log=(self.root/'runs/frontend.log').open('ab');self.logs.append(log)
        self.front=subprocess.Popen([shutil.which('node'),str(ROOT/'novotent_gateway.cjs'),str(self.pointer),str(self.front_port)],
                                   stdout=log,stderr=log,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self.front_url='http://127.0.0.1:'+str(self.front_port)
        for _ in range(100):
            try:
                self.check_front();return
            except OSError:time.sleep(.1)
        raise RuntimeError('Gateway startup failed')

    def check_front(self):
        status,info,_=request(self.front_url,'/__release')
        assert status==200 and info['commit']==self.manifest['commit']
        status,html,headers=request(self.front_url,'/sales')
        assert status==200 and b'/static/js/' in html
        assert headers['X-Release-Commit']==self.manifest['commit']
        status,body,_=request(self.front_url,'/__backend/auth/login',self.ready_data())
        assert status==200 and body['success']

    def hook(self,name,release,data):
        super().hook(name,release,data)
        if hasattr(self,'pointer') and name in ('switch','rollback','quiesce','resume'):
            self.set_front(self.active)
        if hasattr(self,'pointer') and name in ('post_check','previous_check'):
            self.check_front()

    def close(self):
        if hasattr(self,'front'):
            self.front.terminate();self.front.wait(timeout=10)
        super().close()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--sources',type=Path,required=True)
    parser.add_argument('--artifact',type=Path,required=True)
    args=parser.parse_args()
    app=PackagedNovotent(args.sources.resolve(),args.artifact.resolve())
    try:
        app.start('old',app.root/'data');app.setup_controller();app.start_front()
        app.seed();app.business_check()
        outcomes=[]
        for failure in (None,'post_check'):
            app.failure=failure
            result=Pilot(app.root).deploy(app.root/'incoming/new')
            assert result['status']==('success' if failure is None else 'rolled_back'),result
            app.check_front();app.business_check()
            outcomes.append(result['status'])
        restored=Pilot(app.root).restore_snapshot(result['run'],'packaged-restore')
        for release in app.instances:app.stop(release)
        shutil.copytree(restored/'release',app.root/'releases/recovered')
        app.database_override='verify_backup';app.start('recovered',restored/'data');app.active='recovered'
        app.set_front('recovered');app.check_front();app.business_check()
        print(json.dumps({'commit':app.manifest['commit'],'deployment':outcomes,'backup_restore':'passed','frontend_api':'passed'}))
    finally:app.close()


if __name__=='__main__':main()
