# F · Installation, backup and restore

`bkops.py` runs the combined binary as a systemd user service owned by an ordinary Linux user. It also backs up and restores a stopped node. It never uses root, the network, `systemctl` or `loginctl`. You run those commands yourself.

Requirements:

- Linux with systemd, cgroup v2 and `/usr/bin/python3` 3.11 or later
- Unprivileged user namespaces. Some distributions restrict them, for example Ubuntu through AppArmor. The service then exits 69. Allowing them is an administrator's decision.

## Install

```sh
lanes/F/ops/bkops.py install /path/to/bloodkube red n1 combined
lanes/F/enrollment/enroll.py enroll /path/to/offline/issuer ~/.local/state/bloodkube
systemctl --user daemon-reload
systemctl --user enable --now bloodkube.service
```

See [enrollment](../enrollment/README.md) for creating the issuer and the administrator credentials.

| Path | Content |
| --- | --- |
| `~/.local/state/bloodkube` | Node state, mode 0700. Change it with `--state` |
| `~/.local/lib/bloodkube/ID` | The binary and `bkops.py`, named by their content |
| `~/.config/systemd/user/bloodkube.service` | The unit. Change its name with `--unit` |

The combined role uses the controller profile, which supports only node `n1`. Add `--api-only` for plain `start`. The `server` and `worker` roles always use plain `start`.

**Repeating the same install changes nothing** and can be done while the node runs. Install exits 65 before changing anything if the identity, state directory or profile differs, or if `bkops` did not write the unit. Keep local changes in a drop-in with `systemctl --user edit bloodkube`.

To upgrade, back up first, then install the new binary, run `daemon-reload` and restart the service. The running node keeps using its old release until then. To go back, install the old binary again. This does not undo state written by the newer one. Old releases stay in the library directory until you delete them.

## Storage guard

Install gives the state directory a random name in `storage.id` and records it in the unit together with the identity of its filesystem. The service checks both before every start, so **it never runs on an empty directory left by a missing mount, on a swapped disk or on an old copy under the mount point**. It writes nothing when it refuses.

To keep the state on its own disk, mount the disk first and use a directory inside the mount:

```sh
lanes/F/ops/bkops.py install /path/to/bloodkube red n1 combined --state /data/bloodkube --mount /data
```

`--mount` is a check for the first installation, when nothing has been recorded yet. Without it, an unmounted `/data` that you can write to would be accepted.

| Found at start | Result |
| --- | --- |
| Another filesystem, no `storage.id`, or read-only | Exit 75, tried again every two seconds. The node starts by itself once the storage is mounted |
| Another `storage.id` on the right filesystem | Exit 65, not retried |
| `api`, `workload` or `workload/claim` is a separate mount | Exit 65, not retried. Mount the whole state directory instead |

Install applies the same rules to an existing unit. After moving the state to another filesystem on purpose, stop the service, check the directory and repeat the install with `--accept-storage`. Then run `daemon-reload` and start the service. Units installed before this guard existed have no protection until you install again with the storage mounted.

- The filesystem is identified by its statfs ID (ext, btrfs including the subvolume, ZFS, overlay and tmpfs) or its UUID (XFS and others). Install exits 69 if it has neither, as with NFS.
- **A block-level clone is indistinguishable from the original.** Do not attach both. An older backup restored to the same filesystem is also accepted, because that is a normal restore.
- The guard runs at start. It does not watch a running node. The node keeps the directory it started in, whatever is mounted over it later.

## Interrupted installation

Repeat the same command. The unit is written last with one rename, so it exists only when the state, release and storage identity are complete. An interrupted upgrade leaves the old unit or the new one.

An interrupted restore leaves the target absent or complete. It can also leave a `.bkops-*` directory beside the target with a copy of the state. Delete it once no restore is running. An interrupted backup can leave a `.bkops-*` file the same way.

## Start at boot

A user service normally starts at login and stops at logout. Enable lingering once to start it at boot:

```sh
loginctl enable-linger
loginctl show-user "$USER" -p Linger    # Linger=yes
```

Some systems require an administrator to run `loginctl enable-linger USER`. The home directory must be available at boot, so a home that is decrypted at login will not work.

```sh
lanes/F/ops/bkops.py boot-check
```

This only reads files. It reports whether the unit, release, storage, credentials, enablement and lingering are in place, and exits 75 if any is not. Run it while the service is stopped or running. It cannot prove a boot, so reboot once **without logging in**, then connect and confirm that the service started before your session:

```sh
systemctl --user show bloodkube -p ActiveState -p ActiveEnterTimestamp -p NRestarts
loginctl list-sessions
```

## Operate

```sh
systemctl --user status bloodkube
journalctl --user -u bloodkube -f
systemctl --user stop bloodkube
```

- **Lost supervisor.** systemd clears the remaining node processes and starts again after two seconds, without a retry limit. The workload process is replaced. Its Pod UID, API revision and claim are kept.
- **Permanent errors.** Exit 64, 65, 69 and 77 are not retried. Exit 77 usually means missing or expired credentials. Run `bloodkube doctor` in the state directory, fix the cause and start the service.
- **Renewal.** Stop the service, run `enroll.py renew`, then start it.
- **Active does not mean ready.** The binary does not notify systemd. Look for the `ready server PID PORT` and `ready worker` lines in the journal.

The supervisor drains and exits when its stdin closes, so the service keeps a private control pipe open as stdin. Stopping the service writes `q` to that pipe and waits for the drain. systemd kills the node if it has not finished after 45 seconds.

The data plane only accepts a network namespace that it owns. **The API therefore listens on loopback inside the node's private namespace**, not on the host. Its port changes on each start. Run clients as the same user:

```sh
nsenter -t "$(systemctl --user show -P MainPID bloodkube)" -U -n --preserve-credentials -- \
    kubectl --server=https://127.0.0.1:PORT --tls-server-name=red.bk.test \
    --certificate-authority=ADMIN/ca.pem --client-certificate=ADMIN/admin.pem --client-key=ADMIN/admin.key \
    get pods -n ns
```

## Back up

Backups are offline. The tool takes the same directory locks as the binary, so it exits 75 if any part of the node is running, and the node cannot start during the copy.

```sh
systemctl --user stop bloodkube
lanes/F/ops/bkops.py backup ~/.local/state/bloodkube /backup/node-2027-01-01.tar
systemctl --user start bloodkube
lanes/F/ops/bkops.py verify /path/to/bloodkube /backup/node-2027-01-01.tar
```

The archive holds the identity, WAL, workload journal, exit history and claim, with a SHA-256 for each file. It is created with mode 0600 and never replaces an existing file.

**Credentials managed by `enroll.py` are left out.** PEM files from any other tool are regular files, so they are included and the command says that the archive contains private keys. In both cases the archive holds API and claim data and is not encrypted. The checksums detect damage, not deliberate changes, so store it somewhere trusted. Back up the offline issuer separately.

Any other symlink, socket or FIFO in the state directory stops the backup with exit 65 and its name. This includes links inside a claim. They are never followed or silently dropped.

## Restore

```sh
systemctl --user stop bloodkube
mv ~/.local/state/bloodkube ~/.local/state/bloodkube.old
lanes/F/ops/bkops.py restore /path/to/bloodkube /backup/node-2027-01-01.tar ~/.local/state/bloodkube
lanes/F/enrollment/enroll.py enroll /path/to/offline/issuer ~/.local/state/bloodkube
systemctl --user start bloodkube
```

Restore never overwrites state. It unpacks beside the target, checks every file against the manifest, and has the binary check the identity and replay the WAL. One rename then publishes the result. A failure leaves the target as it was. Keep the old directory until the restored node works.

On a new machine, run `mkdir -p ~/.local/state`, restore and enroll, then install with the same cluster, node and role. The architecture must match the recorded identity. On a machine that already has the unit, restoring to another filesystem needs `install --accept-storage`, and so does an archive made before the storage guard existed.

A restore returns the API to an earlier revision, so restart any client that was watching it. Never run the original and the restored copy at the same time.

## Remove

```sh
systemctl --user disable --now bloodkube
rm ~/.config/systemd/user/bloodkube.service
systemctl --user daemon-reload
```

State, releases and lingering are left in place.

## Test

```sh
lanes/F/ops/run.sh                 # builds the combined binary offline
lanes/F/ops/run.sh ./bloodkube     # uses an existing one
```

`test_ops.py` covers installation, archives, damaged and hostile input, and enrollment in temporary directories. `test_live.py` runs the unit under a real systemd user manager inside `bwrap`, with its own PID, network and cgroup namespaces and a temporary home. It needs `bwrap`, `nsenter`, `openssl` and a writable cgroup. It kills the supervisor with SIGKILL and SIGTERM, stops, backs up, restores, re-enrolls and starts a second manager. It then removes, empties and swaps the storage, boots before the storage is mounted, and restores to an empty home and a new disk.

`test_storage.py` covers the guard with tmpfs and bind mounts in a private user and mount namespace, which needs `unshare` and `setpriv` from util-linux. It also kills install, upgrade and restore before each of their changes, and completes them afterwards. All suites run at the same time.

The separate [C9 KVM test](../../../integration/c/C9.md) boots real logind with lingering, reboots with an ext4 home and restores to a new virtual disk. The host user manager, XFS and ZFS mounts, running disk removal, arm64, other systemd versions and power loss during installation or restore remain untested here.
