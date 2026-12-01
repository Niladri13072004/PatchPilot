# Storage management

The following inventory describes the Windows development host. Sizes are approximate and grow as the application runs.

| Component | Current location | Size | Configuration and cleanup |
|---|---|---:|---|
| Repository source and transient download archive | `%USERPROFILE%\.patchpilot\workspaces` by default | Per configured 100 MiB source and archive limits | `PATCHPILOT_WORKSPACE_ROOT` selects a dedicated absolute worker-host directory. Lease-bound workspaces are cleaned after use or recovery. Untracked directories require manual inspection. |
| Active Docker images, containers and volumes | Inside `.patchpilot/vm/fedora-pristine.qcow2` | VM disk file about 4.8 GiB | Docker manages its own storage inside the VM. Moving the workspace root has no effect on it. |
| Older VM image and compressed download | `.patchpilot/vm/fedora.qcow2` and `fedora.qcow2.xz` | About 1.9 GiB and 0.8 GiB | Retained local files. Inspect before manual removal. |
| PostgreSQL | `.patchpilot/postgres-test-tools/studio-data` | About 58 MiB | Local helper uses its configured directory. Back up and stop PostgreSQL before relocation. |
| Test logs and local acceptance copies | `.patchpilot` | Acceptance copies about 18 KiB, logs variable | Local files. Acceptance copies are outside database retention. |
| Session reports and patch artifacts | PostgreSQL | Variable | Patch content expires after seven days and session records after 30 days under the worker purge policy. |
| Frontend dependencies and build cache | `studio/node_modules`, `studio/.next` | About 428 MiB and 112 MiB | Recreated by local npm setup and build. |

## Moving the VM disk

The disk location can be changed independently of repository workspaces. The existing VM, images and containers are preserved by copying the complete disk while the VM is stopped. The original must be retained until the copied VM has been verified. The following is a manual procedure. It has not been exercised on this machine.

1. Finish or cancel all active repairs. Record image and container IDs with `docker image ls --no-trunc` and `docker ps -a --no-trunc` on the VM.
2. Shut down the guest cleanly using the existing private SSH connection and confirm that the QEMU process has exited. Never copy an active disk. If shutdown fails, stop and resolve the VM state before continuing.
3. Check available space on `D:`. Allow at least the current disk file size plus room for future VM growth. Create a dedicated directory such as `D:\PatchPilotVM`.
4. Copy `.patchpilot\vm\fedora-pristine.qcow2` into that directory without overwriting an existing file. Compare SHA-256 hashes of both complete files.
5. Set `PATCHPILOT_VM_STORAGE_ROOT=D:\PatchPilotVM` in the operator environment and run `python -m scripts.start_fixture_vm`. The launcher reports both the VM disk and workspace paths, requires the existing disk and QEMU files, and checks that the private SSH port is free.
6. Confirm `ssh -F .patchpilot/vm/ssh_config patchpilot-worker 'sudo -n docker version'`, then compare the image and container IDs recorded before the copy. Run the bundled fixture acceptance procedure in the demo runbook.
7. Keep the original disk until the copied environment and recovery procedure have been independently verified. Restore the original setting if verification fails.

The launcher does not copy, overwrite, or delete disk files. VM startup with the relocated disk and preservation of the Docker inventory remain unverified until the procedure is performed.
