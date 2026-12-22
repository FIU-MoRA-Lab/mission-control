"""Connect the native viewer's local pipe to the boat's ROS services."""

from contextlib import redirect_stdout
import sys

from .client import ZenohClient
from .stdio import serve


def main():
    output = sys.stdout
    with redirect_stdout(sys.stderr):
        client = ZenohClient()
        transport = None

        def dispatch(request):
            nonlocal transport
            if transport is None or transport.process.poll() is not None:
                if transport is not None:
                    transport.close()
                transport = client.sdk_transport()
            path = request["path"]
            body = request.get("body")
            if path == "/sdk/state" and body is None:
                return transport.request("/viewer/state")
            if path != "/command" or not isinstance(body, dict):
                raise ValueError("Unsupported viewer request")
            if body.get("action") == "manual_active" and body.get("active") is False:
                return {"ok": True}
            return transport.request(path, body)

        try:
            serve(dispatch, output)
        finally:
            if transport is not None:
                transport.close()


if __name__ == "__main__":
    main()
