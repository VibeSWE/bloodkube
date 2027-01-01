"""Test-only NBD write cache on a private Unix socket for a single QEMU."""
import socket
import struct
import threading


class Disk:
    def __init__(self, image, path, before_ack=None):
        self.before_ack = before_ack
        self.stable = bytearray(image)
        self.live = bytearray(image)
        self.dirty = []
        self.flushes = 0
        self.error = None
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(str(path))
        self.listener.listen(1)
        self.worker = threading.Thread(target=self.serve, daemon=True)
        self.worker.start()

    def serve(self):
        try:
            conn, _ = self.listener.accept()
            with conn, conn.makefile("rb") as stream:
                # Oldstyle handshake. Advertise FLUSH, no FUA or discard.
                conn.sendall(struct.pack(">8sQQI124x", b"NBDMAGIC", 0x420281861253,
                                         len(self.live), 1 | 4))
                while header := stream.read(28):
                    if len(header) < 28:
                        return
                    magic, op, handle, pos, size = struct.unpack(">II8sQI", header)
                    assert magic == 0x25609513 and pos + size <= len(self.live)
                    payload = b""
                    if op == 0:
                        payload = self.live[pos:pos+size]
                    elif op == 1:
                        data = stream.read(size)
                        if len(data) != size:
                            return
                        self.live[pos:pos+size] = data
                        self.dirty.append((pos, pos+size))
                        if self.before_ack and self.before_ack(self, pos, size):
                            return
                    elif op == 2:
                        return
                    elif op == 3:
                        for a, b in self.dirty:
                            self.stable[a:b] = self.live[a:b]
                        self.dirty.clear()
                        self.flushes += 1
                    else:
                        raise ValueError(f"unexpected NBD operation {op}")
                    conn.sendall(struct.pack(">II8s", 0x67446698, 0, handle) + payload)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            self.error = exc
        finally:
            self.listener.close()

    def finish(self):
        self.worker.join(timeout=3)
        if self.error:
            raise self.error
        assert not self.worker.is_alive(), "QEMU never connected to the fixture disk"
