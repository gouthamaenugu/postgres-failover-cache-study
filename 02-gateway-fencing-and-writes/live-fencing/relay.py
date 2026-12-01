"""Interrupt only the old gateway's TCP path to PostgreSQL, including established sockets."""
import select
import socket
from socketserver import BaseRequestHandler, ThreadingTCPServer
from threading import Lock, Thread


class Forward(BaseRequestHandler):
    def handle(self):
        relay = self.server
        with relay.guard:
            if not relay.enabled:
                return
            winner = socket.create_connection(("127.0.0.1", relay.destination), timeout=3)
            pair = (self.request, winner)
            relay.pairs.add(pair)
        try:
            while True:
                ready, _, _ = select.select(pair, [], [])
                for source in ready:
                    data = source.recv(65536)
                    if not data:
                        return
                    target = winner if source is self.request else self.request
                    target.sendall(data)
        except OSError:
            pass
        finally:
            with relay.guard:
                relay.pairs.discard(pair)
            winner.close()


class Relay(ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, destination):
        super().__init__(("127.0.0.1", 0), Forward)
        self.destination = destination
        self.pairs = set()
        self.enabled = True
        self.guard = Lock()
        self.thread = Thread(target=self.serve_forever, daemon=True)
        self.thread.start()

    def cut(self):
        with self.guard:
            self.enabled = False
            count = len(self.pairs)
            for pair in self.pairs:
                for sock in pair:
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
            return count

    def restore(self):
        with self.guard:
            self.enabled = True

    def close(self):
        self.cut()
        self.shutdown()
        self.server_close()
        self.thread.join()
