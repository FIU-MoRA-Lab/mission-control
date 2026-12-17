"""Optional Rerun projection of the canonical SQLite archive; run on the GCS."""
import json
import signal
import threading

from .recording import ArchiveFeed


def export(config, args):
    # The Pi's SQLite/DTN7 recorder has no Rerun dependency.
    from boats.bluerobotics.visualization.viewer_stream import ViewerStream
    feed = ArchiveFeed(config, after=args.after, origin=args.origin, agent=args.agent, stream=args.stream)
    stream = ViewerStream(args.output, args.connect)
    stopped = threading.Event()
    count = 0
    def write(record):
        nonlocal count
        stream.record(record)
        count += 1
    previous = {}
    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous[signum] = signal.signal(signum, lambda *_: stopped.set())
        while not stopped.is_set():
            if feed.poll(write):
                continue
            if not args.follow:
                break
            stopped.wait(.1)
        stream.flush()
        print(json.dumps(dict(records=count, after=feed.after, output=str(stream.path))))
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
        feed.close()
        stream.disconnect()
