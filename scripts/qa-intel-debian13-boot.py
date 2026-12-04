"""Boot the pinned Debian 13 cloud image with Cage's signed Intel QEMU and UEFI firmware."""
from pathlib import Path
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time


def check(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def digest(path, algorithm):
    with path.open('rb') as source:
        return hashlib.file_digest(source, algorithm).hexdigest()


def watch_shutdown(process, path):
    deadline = time.monotonic() + 600
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        while True:
            if process.poll() is not None:
                raise RuntimeError('QEMU exited before its monitor opened')
            try:
                client.connect(str(path))
                break
            except (ConnectionRefusedError, FileNotFoundError):
                if time.monotonic() >= deadline:
                    raise TimeoutError('QMP did not open')
                time.sleep(.1)
        with client.makefile('rb') as events:
            client.settimeout(30)
            assert 'QMP' in json.loads(events.readline())
            client.sendall(b'{"execute":"qmp_capabilities"}\r\n')
            while True:
                client.settimeout(max(.1, deadline - time.monotonic()))
                line = events.readline()
                if not line:
                    raise RuntimeError('QMP closed without a guest shutdown')
                event = json.loads(line)
                if 'error' in event:
                    raise RuntimeError(event)
                if event.get('event') == 'SHUTDOWN':
                    assert event['data']['guest'] and event['data']['reason'] == 'guest-shutdown', event
                    return event['data']


def boot(app, report_path, verified_image):
    if (platform.system(), platform.machine()) != ('Darwin', 'x86_64'):
        raise SystemExit('Native Intel macOS is required')
    if output('sysctl', '-n', 'kern.hv_support') != '1':
        raise SystemExit('Hardware virtualization is unavailable')
    translated = subprocess.run(['sysctl', '-in', 'sysctl.proc_translated'], capture_output=True, text=True)
    if translated.stdout.strip() == '1':
        raise SystemExit('Rosetta cannot verify an Intel guest')
    root = Path(__file__).resolve().parents[1]
    bundle = app.resolve() / 'Contents/Resources/intel-macos'
    qemu = bundle / 'runtime/bin/qemu-system-x86_64'
    img = bundle / 'runtime/bin/qemu-img'
    firmware = bundle / 'runtime/share/qemu/edk2-x86_64-code.fd'
    check('codesign', '--verify', '--deep', '--strict', str(app))
    assert output('lipo', '-archs', qemu) == 'x86_64'
    patch = next((root / 'patches/qemu-intel-macos').glob('*.patch'))
    copies = list(bundle.rglob(patch.name))
    assert len(copies) == 1 and copies[0].read_bytes() == patch.read_bytes(), 'Bundled QEMU patch differs'
    template = (root / 'third_party/lima/templates/_images/debian-13.yaml').read_text()
    source = re.search(r'location: "(https://cloud\.debian\.org/[^"]+/debian-13-genericcloud-amd64-[^"]+\.qcow2)"\s+arch: "x86_64"\s+digest: "sha512:([a-f0-9]{128})"', template)
    assert source, 'Pinned Debian x86_64 image missing'
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='cage-boot-', dir='/tmp') as temp:
        workspace = Path(temp)
        image = verified_image.resolve()
        assert digest(image, 'sha512') == source[2], 'Debian image checksum mismatch'
        disk = workspace / 'first-boot.qcow2'
        check(img, 'create', '-q', '-f', 'qcow2', '-F', 'qcow2', '-b', image, disk, '8G')
        seed = workspace / 'seed'
        seed.mkdir()
        nonce = secrets.token_hex(8)
        (seed / 'meta-data').write_text(f'instance-id: qa-{nonce}\nlocal-hostname: qa-debian\n')
        (seed / 'network-config').write_text('version: 2\nethernets: {}\n')
        proof = f'. /etc/os-release; test -d /sys/firmware/efi || exit 1; printf "CAGE_BOOT_{nonce} %s %s %s %s efi\\n" "$ID" "$VERSION_ID" "$(uname -m)" "$(cat /proc/sys/kernel/random/boot_id)" > /dev/ttyS0'
        config = {'runcmd': [['sh','-ec',proof]],'power_state': {'mode':'poweroff','delay':'now','timeout':45,'condition':True}}
        guest_files = root / 'scripts/qa-same-version'
        shipped_cleanup = (root / 'internal/cage/guest-legacy-cleanup.sh').read_bytes()
        signed_backend = (app / 'Contents/Resources/cage').read_bytes()
        assert shipped_cleanup in signed_backend, 'Signed backend does not contain the repaired maintenance script'
        assert shipped_cleanup in (guest_files / 'repair-start.sh').read_bytes(), 'QA script differs from the signed backend'
        config['write_files'] = [
            {'path': '/var/tmp/repair-qa/' + p.name, 'permissions': '0600', 'content': p.read_text()}
            for p in sorted(guest_files.glob('*')) if p.is_file()
        ]
        config['runcmd'].insert(0,['/usr/bin/python3','/var/tmp/repair-qa/check-guest.py','guest',nonce])
        (seed/'user-data').write_text('#cloud-config\n' + json.dumps(config) + '\n')
        cd = workspace / 'seed.iso'
        check('hdiutil','makehybrid','-quiet','-iso','-joliet','-default-volume-name','cidata','-o',cd,seed)
        serial=workspace/'serial.log'
        monitor=workspace/'qmp.sock'
        cmd = [qemu,'-name','qa-debian13','-machine','q35,accel=hvf','-cpu','host','-smp','2','-m','1536M','-display','none','-nic','none','-no-reboot','-qmp',f'unix:{monitor},server=on,wait=off','-serial',f'file:{serial}','-drive',f'if=pflash,format=raw,readonly=on,file={firmware}','-drive',f'if=virtio,format=qcow2,file={disk}','-drive',f'if=virtio,format=raw,readonly=on,file={cd}']
        with (workspace/'qemu.log').open('wb') as log:
            process=subprocess.Popen(cmd, cwd=workspace, stderr=log,stdout=log)
        try:
            shutdown = watch_shutdown(process,monitor)
            assert process.wait(timeout=40) == 0
            data=serial.read_bytes().decode(errors='replace')
            guest=re.search(r'CAGE_BOOT_'+nonce+r' debian 13 x86_64 ([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}) efi(?:\s|$)',data)
            assert guest,'Debian version, architecture, EFI or boot ID missing from the guest serial console'
            record={'macOS':platform.mac_ver()[0],'hostArch':platform.machine(),'hypervisor':'HVF only','qemu':output(qemu,'--version').splitlines()[0],'qemuSHA256':digest(qemu,'sha256'),'firmwareSHA256':digest(firmware,'sha256'),'patchSHA256':digest(patch,'sha256'),'image':source[1],'imageSHA512':source[2],'guestOS':'Debian 13','guestArch':'x86_64','guestUEFI':True,'guestBootID':guest[1],'shutdown':shutdown}
            maintenance = re.search(r'CAGE_MAINT_'+nonce+r' (\{[^\r\n]+\})',data)
            if not maintenance:
                failures = [line for line in data.splitlines() if 'CAGE_QA_FAILURE_' in line]
                raise RuntimeError('Guest maintenance receipt unavailable: '+str(failures))
            result = json.loads(maintenance[1])
            assert result['oldExit']==1 and result['repairExit']==0 and result['realRemovalFailureExit']!=0
            assert all(result[k] is True for k in ('oldPendingWithoutManifest','priorManifestPreservedOnFailure','legacyProcessForwarded','retryCommittedManifest','pendingCleared','personalFilePreserved'))
            assert result['repairScriptSHA256']==digest(guest_files/'repair-start.sh','sha256')
            record.update(maintenance=result,signedBackendContainsRepairedCleanup=True)
            report_path.write_text(json.dumps(record,indent=2)+'\n')
            print(json.dumps(record),flush=True)
        finally:
            if process.poll() is None:
                process.terminate()
                try: process.wait(timeout=5)
                except subprocess.TimeoutExpired: process.kill(); process.wait()
            for f in (serial,workspace/'qemu.log'):
                if f.is_file():shutil.copyfile(f,report_path.parent/f.name)


if __name__ == '__main__':
    boot(Path(sys.argv[1]),Path(sys.argv[2]),Path(sys.argv[3]))
