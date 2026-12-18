"""Bounded local group commit for synchronous journal writes.

Each spawned process owns one private socket per storage and may have one
unacknowledged request. Only the PM writer reads the other ends. No public
listener, pickle, manager queue, or automatic retry after an ambiguous commit.
"""

from __future__ import annotations

import json
import logging
import math
import select
import socket
import threading
import time

_MAX_BYTES = 64 * 1024
_MAX_CLIENTS = 64
_MAX_RECORDS = 64
_WINDOW = 0.0  # batch sockets ready together, no sleep on the first arrival
_log = logging.getLogger(__name__)


def remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0 or not math.isfinite(remaining):
        raise TimeoutError("journal commit deadline")
    return remaining


class GroupClient:
    def __init__(self, channel):
        self.channel = channel
        self.lock = threading.Lock()

    def write(self, records, deadline):
        if len(records) > _MAX_RECORDS:
            raise ValueError("group commit record limit")
        packet = json.dumps([deadline, records], allow_nan=False, ensure_ascii=False).encode() + b"\n"
        if len(packet) > _MAX_BYTES:
            raise ValueError("group commit byte limit")
        if not self.lock.acquire(timeout=remaining(deadline)):
            raise TimeoutError("journal channel busy")
        try:
            self.channel.settimeout(remaining(deadline))
            self.channel.sendall(packet)
            self.channel.settimeout(remaining(deadline))
            answer = self.channel.recv(1)
            remaining(deadline)
            if answer not in (b"0", b"1"):
                raise ConnectionError("journal writer disconnected")
        except Exception:
            # A late reply must never acknowledge the next request.
            self.channel.close()
            raise
        finally:
            self.lock.release()
        if answer == b"0":
            raise RuntimeError("group commit refused")
        return len(records)


class GroupWriter:
    def __init__(self, commit, connection):
        self.commit = commit
        self.connection = connection
        self.lock = threading.Lock()
        self.pending = {}
        self.closed = False
        self.reader, self.wake = socket.socketpair()
        self.wake.setblocking(False)
        self.thread = threading.Thread(target=self._run, name="journal-group-commit", daemon=True)
        self.thread.start()

    def connect(self):
        with self.lock:
            if self.closed or len(self.pending) >= _MAX_CLIENTS:
                raise RuntimeError("group commit writer closed or full")
            peer, client = socket.socketpair()
            peer.setblocking(False)
            self.pending[peer] = bytearray()
            self.wake.send(b"+")
            return client

    def close(self):
        with self.lock:
            self.closed = True
            self.wake.close()
        self.thread.join(timeout=1)

    def _drop(self, peer):
        with self.lock:
            self.pending.pop(peer, None)
        peer.close()

    def _collect(self):
        batch = {}
        until = None
        while True:
            with self.lock:
                if self.closed:
                    return None
                readers = [self.reader, *(peer for peer in self.pending if peer not in batch)]
            if batch and (len(readers) == 1 or time.monotonic() >= until):
                return batch
            ready, _, _ = select.select(readers, [], [], None if not batch else max(0, until - time.monotonic()))
            for peer in ready:
                if peer is self.reader:
                    self.reader.recv(1024)
                    continue
                try:
                    buf = self.pending[peer]
                    part = peer.recv(_MAX_BYTES - len(buf))
                    if not part:
                        self._drop(peer)
                        continue
                    buf.extend(part)
                    if not buf.endswith(b"\n"):
                        if len(buf) == _MAX_BYTES:
                            self._drop(peer)
                        continue
                    deadline, records = json.loads(buf)
                    buf.clear()
                    if not isinstance(records, list) or not 0 < len(records) <= _MAX_RECORDS:
                        raise ValueError("invalid batch")
                    remaining(deadline)
                    batch[peer] = deadline, records
                    until = min(until or time.monotonic() + _WINDOW, deadline)
                except (OSError, ValueError, TypeError, RecursionError, OverflowError):
                    self._drop(peer)

    def _run(self):
        try:
            # Private to this thread for its lifetime. Never put the connection
            # into a pool or a spawn bundle. Each batch ends its own transaction.
            with self.connection() as conn:
                while batch := self._collect():
                    now = time.monotonic()
                    live = {peer: item for peer, item in batch.items() if item[0] > now}
                    ok = False
                    if live:
                        records = [r for _, chunk in live.values() for r in chunk]
                        try:
                            deadline = min(d for d, _ in live.values())
                            ok = self.commit(conn, records, deadline) == len(records)
                        except Exception as exc:
                            conn.rollback()
                            _log.error("Group commit failed (%s)", type(exc).__name__)
                    for peer, (deadline, _) in batch.items():
                        try:
                            confirmed = ok and peer in live and time.monotonic() < deadline
                            peer.sendall(b"1" if confirmed else b"0")
                        except OSError:
                            self._drop(peer)
        finally:
            with self.lock:
                self.closed = True
                self.reader.close()
                self.wake.close()
                for peer in self.pending:
                    peer.close()
                self.pending.clear()
