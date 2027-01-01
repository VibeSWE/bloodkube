# F · Offline certificate enrollment

`enroll.py` creates a local issuer and provisions or renews the credentials read by [lane F](../README.md). It is a separate operator utility. The BloodKube runtime remains one binary and never needs Python, the OpenSSL command or the issuer key.

Use Linux, Python 3.11 or later and the OpenSSL 3 command. Run every command as the ordinary user that runs `bk`. Nothing here uses the network or elevated privilege.

## Create the issuer

```sh
umask 077
lanes/F/enrollment/enroll.py init-ca /path/to/offline/issuer red
```

This creates `ca.key` and `ca.pem` in a new mode 0700 directory. The issuer serves one cluster. It lasts 3650 days unless `--days` selects a shorter lifetime.

The issuer key is **not encrypted by this utility**. Anyone who copies it can issue any identity in the cluster. Keep the directory on encrypted removable storage, attach it only for enrollment and renewal, and keep a protected backup. Never copy it into a node directory. Losing it prevents renewal.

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

Check expiry regularly. This command exits 77 if any installed certificate, including the CA, is invalid or expires within 30 days. It can run while the node is running.

```sh
lanes/F/enrollment/enroll.py check /path/to/node --within 30
```

Renewal needs a maintenance window because **the node must be stopped**. Running `bk` processes hold a directory lock. Renewal exits 75 without changing anything if that lock is held.

1. Send `q` or EOF to the supervisor and wait for it to exit.
2. Run `lanes/F/enrollment/enroll.py renew /path/to/offline/issuer /path/to/node`.
3. Run `bk doctor` in the node directory, then start the node.

Renewal creates new private keys and certificates under the same issuer. It also works after a leaf certificate has expired. The identity files do not change.

## If a command fails

| Exit | Meaning | Action |
| --- | --- | --- |
| 64 | Invalid arguments | Correct the command |
| 65 | Identity, issuer or installed files conflict | Check the paths and cluster. Use `enroll` once, then `renew` |
| 70 | OpenSSL or filesystem failure | Fix the reported cause and retry |
| 75 | Directory unavailable, not private or in use | Check ownership and mode, or stop `bk` |
| 77 | Certificate, key, scope or lifetime rejected | Read the message. Renew an expired leaf |

The installed paths are links into `credentials/current`. New credentials are completely generated, validated and synced before one atomic rename selects them. An earlier failure leaves the previous credentials active. If the process is killed, either the complete old set or the complete new set is active. Run the command again to clean up. After an interrupted first enrollment, `check` reports `not enrolled` until `enroll` succeeds.

If the message says **durability is unconfirmed**, the new set is active but the disk did not confirm the change. Fix the disk problem, then run `check` and `renew`. The old set remains on disk until a later run.

After a successful renewal the previous keys are deleted. This is ordinary file deletion, not secure erasure. Back up the whole `credentials` directory with its links if you need to restore it. Do not edit files inside it.

## Limits

- Existing credential files created by another tool are never adopted or replaced. Stop the node and move them elsewhere before enrolling. Every peer must then use the new issuer.
- CA replacement, overlapping trust, certificate revocation and renewal without downtime are not supported. A copied leaf key remains usable until its certificate expires.
- The issuer and node directories must be available on the same machine. There is no CSR exchange for a remote node, so move only the node's own directory if you prepare it elsewhere.
- X.509 common names hold 64 characters. Worker node names can use at most 52 and server-only names at most 57, although `bk apply` accepts 63.
- The system clock must be correct. New certificates are valid from the moment of issue with no backdating.

## Test

```sh
lanes/F/enrollment/run.sh
```

The runner builds the standalone F binary in a temporary directory using F's existing provider rules. It then uses disposable issuers and node directories for every test. To skip the binary build, run `python3 -B lanes/F/enrollment/test_enroll.py`. This omits the runtime and admin loader checks. The expired-certificate test needs OpenSSL 3.4 or later.
