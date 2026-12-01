"""Start the existing PatchPilot Linux VM from a configurable disk directory."""

import os
from pathlib import Path
import socket
import subprocess
import sys


def main():
    project = Path(__file__).resolve().parents[1]
    config = project / ".patchpilot" / "vm"
    configured = os.environ.get("PATCHPILOT_VM_STORAGE_ROOT", "").strip()
    storage = Path(configured) if configured else config
    if not storage.is_absolute() or not storage.is_dir():
        raise SystemExit("PATCHPILOT_VM_STORAGE_ROOT must name an existing absolute directory")
    disk = storage / "fedora-pristine.qcow2"
    qemu = config / "qemu" / "qemu-system-x86_64.exe"
    ignition = config / "guest.ign"
    for required in (disk, qemu, ignition):
        if not required.is_file():
            raise SystemExit(f"Required existing VM file is missing: {required}")
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", 2227))
        except OSError:
            raise SystemExit("Port 2227 is in use. Stop the existing VM first.") from None
    print(f"VM disk: {disk.resolve()}", flush=True)
    print(f"Workspace root: {os.environ.get('PATCHPILOT_WORKSPACE_ROOT') or Path.home() / '.patchpilot' / 'workspaces'}", flush=True)
    return subprocess.call([
        str(qemu), "-machine", "q35,kernel-irqchip=off", "-accel", "whpx", "-cpu", "Skylake-Client",
        "-smp", "2", "-m", "2304", "-display", "none", "-monitor", "none",
        "-serial", f"file:{config / 'serial-configured.log'}",
        "-drive", f"if=virtio,format=qcow2,file={disk.resolve()}",
        "-fw_cfg", f"name=opt/com.coreos/config,file={ignition.resolve()}",
        "-nic", "user,model=virtio,hostfwd=tcp:127.0.0.1:2227-:22",
    ], cwd=config)


if __name__ == "__main__":
    sys.exit(main())
