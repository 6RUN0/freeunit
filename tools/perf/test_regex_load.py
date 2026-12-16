"""Black-box tests for the Unix-socket HTTP benchmark client."""

import json
import socket
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path


class RegexLoadTest(unittest.TestCase):
    """Verify response bodies and closed connections are accounted for."""

    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.temporary.name) / "regex-load"
        subprocess.run(
            [
                "go",
                "build",
                "-o",
                cls.binary,
                Path(__file__).with_name("regex-load.go"),
            ],
            check=True,
        )

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def test_accepts_error_body_and_reconnects_after_close(self):
        socket_path = Path(self.temporary.name) / "http.sock"
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(str(socket_path))
        listener.listen()

        def serve():
            for _ in range(16):
                connection, _ = listener.accept()
                with connection:
                    request = b""
                    while b"\r\n\r\n" not in request:
                        part = connection.recv(4096)
                        if not part:
                            raise ConnectionError("request ended before the header")
                        request += part
                    connection.sendall(
                        b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n"
                        b"Content-Length: 3\r\n\r\nbad"
                    )
            listener.close()

        thread = threading.Thread(target=serve)
        thread.start()
        result = json.loads(
            subprocess.check_output(
                [
                    self.binary,
                    "-socket",
                    socket_path,
                    "-count",
                    "16",
                    "-status",
                    "400",
                    "-body-bytes",
                    "-1",
                    "-connection",
                    "close",
                ]
            )
        )
        thread.join(timeout=2)

        self.assertFalse(thread.is_alive())
        self.assertEqual(result["closed"], 16)
        self.assertEqual(result["body_bytes"], 3)


if __name__ == "__main__":
    unittest.main()
