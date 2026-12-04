"""Runs only on a new disposable VM's writable first-boot overlay."""
from pathlib import Path
import hashlib,json,os,subprocess,sys,time,traceback
root=Path(__file__).resolve().parent
manifest=Path('/etc/workbench/components.json')
pending=manifest.with_suffix('.updating')
mode=sys.argv[1]
assert mode in ('guest','container')
audit=sys.argv[2]
serial=Path('/dev/ttyS0') if mode=='guest' else Path('/dev/stdout')
def say(s):
    with serial.open('w') as stream:print(s,file=stream)
def run(version):
    return subprocess.run(['/bin/bash',str(root/(version+'-start.sh'))],capture_output=True,text=True)
def main():
    assert not manifest.exists() and not pending.exists()
    old=(root/'old-expected.json').read_bytes()
    repair=(root/'repair-expected.json').read_bytes()
    assert json.loads(old)['revision']!=json.loads(repair)['revision']
    assert json.loads(old)['app_version']==json.loads(repair)['app_version']=='0.2.5'
    old_run=run('old')
    assert old_run.returncode==1 and pending.exists() and not manifest.exists(),(old_run.returncode,old_run.stderr)
    fixed=run('repair')
    assert fixed.returncode==0 and not pending.exists() and manifest.read_bytes()==repair,(fixed.returncode,fixed.stderr)
    canary=Path('/home/upgrade-qa-keepsake')
    assert not canary.exists()
    canary.write_text('personal file retained\n')
    manifest.write_bytes(old)
    invalid=Path('/usr/local/share/cage-webvnc')
    assert not invalid.exists()
    invalid.mkdir(parents=True)
    (invalid/'marker').touch()
    failure=run('repair')
    assert failure.returncode!=0 and str(invalid) in failure.stderr and pending.exists() and manifest.read_bytes()==old,(failure.returncode,failure.stderr)
    (invalid/'marker').unlink()
    invalid.rmdir()
    current=Path('/usr/local/libexec/claude-account')
    former=Path('/usr/local/bin/cage-claude-account')
    assert not current.exists() and not former.exists()
    current.parent.mkdir(parents=True,exist_ok=True)
    former.parent.mkdir(parents=True,exist_ok=True)
    current.write_text('#!/bin/sh\nprintf "%s %s" "$ACCOUNT_PROFILE_ID" "$1"\n')
    current.chmod(0o755)
    former.touch()
    child=subprocess.Popen(['sleep','90'],env={**os.environ,'CAGE_WORKBENCH':'1'})
    try:
        active=run('repair')
        assert active.returncode==0 and not pending.exists() and manifest.read_bytes()==repair and former.exists(),(active.returncode,active.stderr)
        forwarded=subprocess.check_output([str(former),'received'],env={**os.environ,'CAGE_CLAUDE_ACCOUNT_ID':'fixture'},text=True)
        assert forwarded=='fixture received'
    finally:
        child.terminate()
        child.wait(timeout=10)
    final=run('repair')
    assert final.returncode==0 and not pending.exists() and manifest.read_bytes()==repair and not former.exists(),(final.returncode,final.stderr)
    assert canary.read_text()=='personal file retained\n'
    result=dict(oldExit=old_run.returncode,oldPendingWithoutManifest=True,repairExit=fixed.returncode,oldManifestRevision=json.loads(old)['revision'],newManifestRevision=json.loads(repair)['revision'],realRemovalFailureExit=failure.returncode,priorManifestPreservedOnFailure=True,legacyProcessForwarded=True,retryCommittedManifest=True,pendingCleared=True,personalFilePreserved=True,repairScriptSHA256=hashlib.sha256((root/'repair-start.sh').read_bytes()).hexdigest())
    say('CAGE_MAINT_'+audit+' '+json.dumps(result,separators=(',',':')))
try:main()
except Exception as e:
    say('CAGE_QA_FAILURE_'+audit+' '+repr(e)+' '+str(traceback.extract_tb(e.__traceback__)[-1]))
    raise
