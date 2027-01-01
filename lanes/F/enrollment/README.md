# F · Offline certificate enrollment

`enroll.py` creates a local issuer and provisions or renews the credentials read by [lane F](../README.md). It is a separate operator utility. The BloodKube runtime remains one binary and never needs Python, the OpenSSL command or the issuer key.

Use Linux, Python 3.11 or later and the OpenSSL 3 command. Run every command as the ordinary user that runs `bk`. Nothing here uses the network or elevated privilege.

## Create the issuer

```sh
umask 077
lanes/F/enrollment/enroll.py init-ca /path/to/offline/issuer red
```

This creates `ca.key` and `ca.pem` in a new mode 0700 directory. The issuer serves one cluster. It lasts 3650 days unless `--days` selects a shorter lifetime. The command prints the issuer's SHA-256 fingerprint. Record it somewhere separate from the issuer, because recovery uses it to confirm the right issuer.

The issuer key is **not encrypted by this utility**. Anyone who copies it can issue any identity in the cluster. Keep the directory on encrypted removable storage, attach it only for enrollment and renewal, and keep a protected backup. Never copy it into a node directory. Losing it prevents renewal.

If `init-ca` is killed, a hidden `.ISSUER.*` directory may remain beside the requested path. It can hold an unused private key. No node trusts it, so delete it and run the command again.

## Enroll a node

Create the node identity first. The cluster, node and role come from that committed identity, so they are not repeated here.

```sh
mkdir -m 700 /path/to/node
(cd /path/to/node && /path/to/bk apply red n1 combined linux/amd64)
lanes/F/enrollment/enroll.py enroll /path/to/offline/issuer /path/to/node
(cd /path/to/node && /path/to/bk doctor)
```

| Role | Installed beside `identity` |
| --- | --- |
| `server` | `ca.pem`, `server.pem`, `server.key` |
| `worker` | `ca.pem`, `worker.pem`, `worker.key` |
| `combined` | All of the above |

For the administrator client, use a separate private directory with no node identity. Add `--admin` to every command for it.

```sh
mkdir -m 700 /path/to/admin
lanes/F/enrollment/enroll.py enroll /path/to/offline/issuer /path/to/admin --admin
```

Certificates last 90 days by default. `--days` accepts 1 to 397. The issuer must outlive the requested period.

## Renew

Check expiry regularly. This command exits 77 if any installed certificate, including the CA, is invalid or expires within 30 days. It can run while the node is running. It also prints the fingerprint of the installed issuer.

```sh
lanes/F/enrollment/enroll.py check /path/to/node --within 30
```

Renewal needs a maintenance window because **the node must be stopped**. Running `bk` processes hold a directory lock. Renewal exits 75 without changing anything if that lock is held.

1. Send `q` or EOF to the supervisor and wait for it to exit.
2. Run `lanes/F/enrollment/enroll.py renew /path/to/offline/issuer /path/to/node`.
3. Run `bk doctor` in the node directory, then start the node.

Renewal creates new private keys and certificates under the same issuer. The identity files do not change.

## Recover from expiry

Check the system clock first. A wrong clock makes good certificates look expired or not yet valid, and credentials issued under it will be wrong too.

An expired leaf does not stop a running node. New TLS connections fail, `bk doctor` exits 77 and a requested restart keeps the old process. If a service then exits unexpectedly, the whole node stops with exit 70. Once stopped, the node refuses to start. Follow the renewal steps above. Expired leaves need no other treatment.

An expired issuer cannot renew anything. `check` names `ca.pem` as expired. Replace the issuer as described next. Plan this before the issuer's last 90 days, when default renewals start to fail because a certificate cannot outlive its issuer. A shorter `--days` still works until then.

## Replace the issuer

| Situation | Action |
| --- | --- |
| Issuer directory lost or damaged, good backup available | Restore the backup with mode 0700 and run `renew`. No replacement is needed |
| Issuer key lost with no backup | Replace. Existing certificates keep working until they expire, so schedule it |
| Issuer expired or close to it | Replace |
| Issuer key copied or exposed | Stop every node now, then replace |

The old and new issuers are never trusted together. Nodes on different issuers reject each other, so every node and administrator directory in the cluster must move in one maintenance window.

1. Stop every node. `replace-ca` exits 75 if `bk` is running in the directory it changes, but it cannot see other machines.
2. Create one new issuer in a new directory and record the fingerprint it prints.

   ```sh
   umask 077
   lanes/F/enrollment/enroll.py init-ca /path/to/offline/issuer-2 red
   ```

3. Run this for each node directory. Add `--admin` for each administrator directory.

   ```sh
   lanes/F/enrollment/enroll.py replace-ca /path/to/offline/issuer-2 /path/to/node --sha256 FINGERPRINT
   ```

4. Run `check` on every directory. Each must exit 0 and print the new fingerprint. Run `bk doctor` in each node directory.
5. Start the nodes. Give the new `ca.pem` to any client that kept its own copy.
6. Back up the new issuer. Destroy the old issuer key and its backups once every directory has moved.

`replace-ca` issues new keys as well as new trust. It requires the same cluster, a valid new issuer that matches `--sha256`, and existing managed credentials. Two issuers for one cluster have the same name, so take the fingerprint from your record of step 2, not from the issuer directory you are about to use. If the command is interrupted or you lost its result, run it again with the same arguments.

To go back while the old issuer is still valid and uncompromised, run `replace-ca` with the old issuer and its fingerprint in every directory.

## If a command fails

| Exit | Meaning | Action |
| --- | --- | --- |
| 64 | Invalid arguments | Correct the command |
| 65 | Identity, issuer or installed files conflict | Check the paths and cluster. Use `enroll` once, then `renew` |
| 70 | OpenSSL or filesystem failure | Fix the reported cause and retry |
| 75 | Directory unavailable, not private or in use | Check ownership and mode, or stop `bk` |
| 77 | Certificate, key, scope or lifetime rejected | Read the message. Renew an expired leaf. Replace an expired issuer |

The installed paths are links into `credentials/current`. New credentials are completely generated, validated and synced before one atomic rename selects them. An earlier failure leaves the previous credentials active. If the process is killed, either the complete old set or the complete new set is active. Run the command again to clean up. After an interrupted first enrollment, `check` reports `not enrolled` until `enroll` succeeds.

If the message says **durability is unconfirmed**, the new set is active but the disk did not confirm the change. Fix the disk problem, run `check`, then repeat the command. Use `renew` if it was a first enrollment. The old set remains on disk until a later run has synced the selection, including after a kill at that point.

After a successful renewal the previous keys are deleted. This is ordinary file deletion, not secure erasure. Back up the whole `credentials` directory with its links if you need to restore it. Do not edit files inside it.

## Limits

- Existing credential files created by another tool are never adopted or replaced. Stop the node and move them elsewhere before enrolling. Every peer must then use the new issuer.
- Overlapping trust, certificate revocation and renewal without downtime are not supported. A copied leaf key remains usable until its certificate expires or the issuer is replaced everywhere.
- Issuer replacement is per directory. Nothing detects a node that was left on the old issuer, apart from its `check` output and its refused connections.
- The issuer and node directories must be available on the same machine. There is no CSR exchange for a remote node, so move only the node's own directory if you prepare it elsewhere.
- X.509 common names hold 64 characters. Worker node names can use at most 52 and server-only names at most 57, although `bk apply` accepts 63.
- The system clock must be correct. New certificates are valid from the moment of issue with no backdating.

## Test

```sh
lanes/F/enrollment/run.sh
```

The runner builds the standalone F binary in a temporary directory using F's existing provider rules. It then uses disposable issuers and node directories for every test. To skip the binary build, run `python3 -B lanes/F/enrollment/test_enroll.py`. This omits the runtime and admin loader checks. The expiry tests need OpenSSL 3.4 or later.

The interruption test sends SIGKILL before each filesystem change and key or certificate creation in `enroll`, `renew` and `replace-ca`. After each kill it requires one complete old or new set, asks F's `doctor` to accept it, and retries. The runtime tests let certificates expire under a running F, replace an expired issuer and confirm that F rejects unexpired credentials from the replaced issuer. These are process kills, not power cuts. To run one group, pass its class name, for example `test_enroll.py Recovery`.
