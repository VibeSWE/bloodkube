"""Disposable fixture only. Two real netns clients and an echo workload."""
import ctypes
import errno
import json
import os
import select
import socket
import struct
import subprocess
import sys
import time

if not __debug__:
    raise RuntimeError("the namespace driver requires assertions")

NODE = '10.0.0.254'
VIP = '10.96.0.1'
POD = '10.0.0.1'


def addresses():
    return sorted((name, i['local'], i['prefixlen'])
                  for link in json.loads(subprocess.check_output(['ip', '-j', '-4', 'addr']))
                  for name in [link['ifname']] for i in link['addr_info'])


def read_exact(sock, size):
    data = sock.recv(size, socket.MSG_WAITALL)
    assert len(data) == size, data
    return data


def resolve(tcp, expected, name='SvC.ns.svc.cluster.local', rcode=0, kind=1):
    labels = b''.join(bytes([len(x)]) + x.encode() for x in name.split('.'))
    question = labels + b'\0' + struct.pack('!HH', kind, 1)
    query = struct.pack('!6H', 517, 256, 1, 0, 0, 0) + question
    with socket.socket(type=socket.SOCK_STREAM if tcp else socket.SOCK_DGRAM) as sock:
        sock.settimeout(3)
        sock.connect((NODE, 53))
        if tcp:
            sock.sendall(struct.pack('!H', len(query)) + query)
            data = read_exact(sock, int.from_bytes(read_exact(sock, 2), 'big'))
        else:
            sock.send(query)
            data = sock.recv(512)
    header = struct.unpack('!6H', data[:12])
    assert header == (517, 0x8500 | rcode, 1, len(expected), 0, 0), header
    assert data[12:len(query)] == question
    answers = data[len(query):]
    for ip in expected:
        assert answers[:16] == struct.pack('!HHHIH', 0xc00c, 1, 1, 5, 4) + socket.inet_aton(ip)
        answers = answers[16:]
    assert not answers


def check_tcp(ip, port, allowed=True):
    try:
        with socket.create_connection((ip, port), timeout=3) as conn:
            conn.sendall(b'pod-check')
            conn.shutdown(socket.SHUT_WR)
            data = conn.recv(64, socket.MSG_WAITALL)
            assert data == (b'workload:pod-check' if allowed else b''), data
    except TimeoutError:
        subprocess.run(["ip","neigh"])
        raise
    except OSError as err:
        # The proxy may reject an empty backend set before shutdown or on read.
        if allowed or err.errno not in (errno.ECONNREFUSED, errno.ECONNRESET,
                                        errno.EPIPE, errno.ENOTCONN):
            raise


def worker(channel):
    assert ctypes.CDLL(None).unshare(0x40000000) == 0  # CLONE_NEWNET
    channel.send(os.readlink('/proc/self/ns/net').encode())
    listener = None
    while True:
        ready, _, _ = select.select([channel] + ([listener] if listener else []), [], [])
        if listener in ready:
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(3)
                conn.sendall(b'workload:' + read_exact(conn, 9))
        if channel not in ready:
            continue
        command, *args = json.loads(channel.recv(4096))
        if command == 'stop':
            return
        if command == 'serve':
            listener = socket.socket()
            listener.bind((POD, 8080))
            listener.listen()
            private = socket.socket()
            private.bind((POD, 8082))
            private.listen()
        elif command == 'denied':
            with socket.socket() as probe:
                probe.settimeout(3)
                result = probe.connect_ex((POD, 8082))
                assert result in (errno.EACCES, errno.EHOSTUNREACH), result
        elif command == 'tcp':
            check_tcp(*args)
        elif command == 'dns':
            resolve(*args)
        elif command == 'policy':
            with socket.socket() as s:
                assert s.connect_ex(('192.0.2.1', 80)) == errno.ENETUNREACH
            routes = json.loads(subprocess.check_output(['ip', '-j', '-4', 'route']))
            assert {r['dst'] for r in routes} == {args[0], NODE, VIP}, routes
            assert all(r['dev'] == 'eth0' for r in routes)
        elif command == 'clean':
            if listener:
                private.close()
                listener.close()
                listener = None
            assert socket.if_nameindex() == [(1, 'lo')]
            assert not subprocess.check_output(['ip', '-4', 'route'])
        else:
            raise ValueError(command)
        channel.send(b'ok')


def start():
    local, remote = socket.socketpair(type=socket.SOCK_SEQPACKET)
    pid = os.fork()
    if not pid:
        local.close()
        worker(remote)
        os._exit(0)
    remote.close()
    local.settimeout(6)
    ns = local.recv(256).decode()
    assert ns
    return pid, local, ns


def ask(child, *args):
    child[1].send(json.dumps(args).encode())
    assert child[1].recv(256) == b'ok', args


def change(kind, row, code='ok'):
    node.stdin.write(kind + ' ' + json.dumps(row) + '\n')
    node.stdin.flush()
    result = json.loads(node.stdout.readline())
    assert result['code'] == code, result
    return result['value']


def lease(child, uid, action='add', code='ok', attempt=1):
    return change('lease', dict(pid=child[0], request=dict(op=action, uid=uid,
                  sandbox='sandbox-' + uid, attempt=attempt)), code)


def services(server, client):
    svc = dict(key='ns/svc', revision=1, deleted=False, headless=False,
               clusterIP=VIP, port=8081, targetPort=8080)
    events = json.load(open('investigations/s3/inputs/endpoint.json'))
    change('service', svc)
    ask(client, 'tcp', VIP, 8081, False)
    change('endpoint', events[0])
    ask(client, 'tcp', VIP, 8081)
    print('E2 ClusterIP echo OK')
    for child in [server, client]:
        for tcp in [False, True]:
            ask(child, 'dns', tcp, [VIP])
    ask(client, 'dns', False, [], 'absent.ns.svc.cluster.local', 3)
    ask(client, 'dns', True, [], 'svc.ns.svc.cluster.local', 0, 28)
    change('endpoint', events[1], 'duplicate')
    change('endpoint', events[2])
    ask(client, 'tcp', VIP, 8081, False)
    ask(client, 'dns', False, [VIP])
    change('service', dict(svc, headless=True, revision=2, clusterIP=''))
    ask(client, 'dns', True, [])
    change('endpoint', events[3])
    change('endpoint', events[4], 'stale')
    ask(client, 'dns', False, [])
    change('endpoint', dict(events[0], revision=4))
    ask(client, 'dns', True, [POD])
    assert lease(server, 'u1', code='duplicate', attempt=3) == POD
    ask(client, 'dns', False, [POD])
    lease(server, 'u1', 'delete', attempt=3)
    ask(client, 'dns', True, [])
    assert lease(server, 'u1', attempt=4) == POD
    ask(client, 'dns', False, [])
    change('endpoint', dict(events[0], revision=4), 'stale')
    ask(client, 'dns', True, [])
    change('endpoint', dict(events[0], revision=5))
    ask(client, 'dns', False, [POD])
    print('E2 replacement at same IP waits for fresh readiness')
    change('service', dict(svc, deleted=True, revision=3))
    change('service', svc, 'stale')
    ask(client, 'dns', False, [], 'svc.ns.svc.cluster.local', 3)
    ask(client, 'tcp', VIP, 8081, False)
    change('endpoint', dict(events[0], revision=6))
    change('service', dict(svc, revision=4))
    ask(client, 'tcp', VIP, 8081, False)
    change('endpoint', dict(events[0], revision=6), 'stale')
    ask(client, 'tcp', VIP, 8081, False)
    change('endpoint', dict(events[0], revision=7))
    ask(client, 'tcp', VIP, 8081)
    print('E3 UDP/TCP DNS, readiness, deletion, replay and Service recreation OK')
    return 4


def run(argv, exercise=services):
    global node
    assert os.getpid() == 1 and os.readlink('/proc/self/ns/net') != sys.argv[1]
    assert socket.if_nameindex() == [(1, 'lo')]
    subprocess.run(['ip', 'link', 'set', 'lo', 'up'], check=True)
    baseline = addresses()
    rules = subprocess.check_output(['ip', '-4', 'rule'])
    server, client = start(), start()
    gone, final = start(), start()  # Fork before creating the control pipe so EOF is observable.
    assert len({server[2], client[2], os.readlink('/proc/self/ns/net')}) == 3
    node = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert node.stdout.readline() == 'ready\n'
    assert b'dport 8082 prohibit' in subprocess.check_output(['ip', '-4', 'rule'])
    # Failed acquisition must leave the first address available for the real add.
    leases = json.load(open('investigations/s3/inputs/lease.json'))
    golden = json.load(open('investigations/s3/golden/lease.json'))
    change('lease', dict(pid=1, request=leases[0]), 'linkError')
    for request, expected in zip(leases, golden['results'], strict=True):
        owner = server if request['sandbox'] == 's1' else client
        value = change('lease', dict(pid=owner[0], request=request), expected['code'])
        assert value == expected['value']
    ask(server, 'clean')
    ask(client, 'policy', POD)
    change('lease', dict(pid=client[0], request=dict(leases[2], op='delete')))
    ask(client, 'clean')
    # Kernel teardown removes a veth pair when the sandbox exits first.
    assert lease(gone, 'gone') == POD
    ask(gone, 'policy', '10.0.0.2')
    gone[1].send(b'["stop"]')
    assert os.waitpid(gone[0], 0)[1] == 0
    gone[1].close()
    for _ in range(100):
        if 'bke1' not in dict(socket.if_nameindex()).values():
            break
        time.sleep(0.01)
    assert 'bke1' not in dict(socket.if_nameindex()).values()
    lease(gone, 'gone', 'delete')
    print('E1 release after sandbox exit OK')
    print('E1 failed bind rollback, live v0 replacement and stale delete OK')
    assert lease(server, 'u1', attempt=3) == POD
    assert lease(server, 'u1', code='duplicate', attempt=3) == POD
    assert lease(client, 'u2') == '10.0.0.2'
    for child, peer in [(server, '10.0.0.2'), (client, POD)]:
        ask(child, 'policy', peer)
    for name in ['all', 'bke1', 'bke2']:
        assert open(f'/proc/sys/net/ipv4/conf/{name}/rp_filter').read().strip() == '1'
    ask(server, 'serve')
    ask(client, 'denied')
    ask(client, 'tcp', POD, 8080)
    print('E1 Pod IP echo and E2 denied TCP/8082, route restrictions OK')
    server_attempt = exercise(server, client) or 3
    for child, uid in [(server, 'u1'), (client, 'u2')]:
        attempt = server_attempt if uid == 'u1' else 1
        lease(child, uid, 'delete', attempt=attempt)
        lease(child, uid, 'delete', 'duplicate', attempt)
        ask(child, 'clean')
        child[1].send(b'["stop"]')
        assert os.waitpid(child[0], 0)[1] == 0
    # Leave a live link for the role's deferred cleanup on EOF.
    assert lease(final, 'final') == POD
    node.stdin.close()
    assert node.wait(timeout=5) == 0
    ask(final, 'clean')
    final[1].send(b'["stop"]')
    assert os.waitpid(final[0], 0)[1] == 0
    final[1].close()
    assert subprocess.check_output(['ip', '-4', 'rule']) == rules
    assert addresses() == baseline and socket.if_nameindex() == [(1, 'lo')]
    assert not subprocess.check_output(['ip', '-4', 'route'])
    assert not subprocess.check_output(['ss', '-H', '-lntu'])
    print('Cleanup OK: both peers removed, baseline addresses, no routes or listeners')


if __name__ == '__main__':
    run(['./node'])
