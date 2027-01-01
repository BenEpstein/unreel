from http.server import ThreadingHTTPServer
from socketserver import TCPServer


class LocalServer(ThreadingHTTPServer):
    def server_bind(self) -> None:
        # HTTPServer's own bind looks up the name of 127.0.0.1: 35 s on GitHub's macOS runner.
        TCPServer.server_bind(self)
        self.server_port = self.server_address[1]
