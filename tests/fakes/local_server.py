from http.server import ThreadingHTTPServer
from socketserver import TCPServer


class LocalServer(ThreadingHTTPServer):
    """A test's site on 127.0.0.1."""

    def server_bind(self) -> None:
        # HTTPServer's own bind looks up the name of 127.0.0.1 for CGI, which no test runs: a GitHub Mac runner
        # answers that lookup after 35 s.
        TCPServer.server_bind(self)
        self.server_port = self.server_address[1]
