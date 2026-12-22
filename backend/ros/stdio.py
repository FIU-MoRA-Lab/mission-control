"""Private JSON request/reply channel for local processes."""

import json
import os
import queue
import subprocess
import sys
import threading


class ProcessTransport:
    def __init__(self, argv, *, timeout=5, env=None, on_close=None):
        self.process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        text=True, encoding="utf-8", env=env)
        self.timeout = timeout
        self.on_close = on_close
        self.lock = threading.Lock()
        self.replies = queue.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        with self.process.stdout as stream:
            for line in stream:
                self.replies.put(line)
        self.replies.put(None)

    def request(self, path, body=None):
        with self.lock:
            try:
                self.process.stdin.write(json.dumps({"path": path, "body": body}, allow_nan=False) + "\n")
                self.process.stdin.flush()
                line = self.replies.get(timeout=self.timeout)
            except (BrokenPipeError, OSError, ValueError) as exc:
                raise RuntimeError("ROS helper is unavailable") from exc
            except queue.Empty as exc:
                # Retire the channel so a late reply can never match a later request.
                self.close()
                raise TimeoutError("ROS helper timed out") from exc
            if line is None:
                raise RuntimeError("ROS helper exited")
            reply = json.loads(line)
            if "error" in reply:
                raise RuntimeError(reply["error"])
            return reply["result"]

    def close(self):
        try:
            if not self.process.stdin.closed:
                try:
                    self.process.stdin.close()
                except BrokenPipeError:
                    pass
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.reader.join(timeout=1)
        finally:
            if self.on_close:
                self.on_close()


def serve(dispatch, output):
    for line in sys.stdin:
        try:
            result = dispatch(json.loads(line))
            encoded = json.dumps({"result": result}, allow_nan=False)
        except (ValueError, TypeError, KeyError, RuntimeError, OSError) as exc:
            encoded = json.dumps({"error": str(exc)})
        try:
            print(encoded, file=output, flush=True)
        except BrokenPipeError:
            # The viewer or SDK can close its reply pipe while a request is in flight.
            # Redirect the buffered stream so interpreter shutdown won't retry it.
            with open(os.devnull, "w") as discard:
                os.dup2(discard.fileno(), output.fileno())
            return
