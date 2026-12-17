"""Retain failed neutral delivery independently of the former control owner."""


class NeutralStop:
    def __init__(self, adapter):
        self.adapter = adapter
        self.next_send = 0.0
        self.error = None

    def poll_stop(self, now):
        if now < self.next_send:
            return False
        self.next_send = now + 0.25
        try:
            self.adapter.neutral()
        except Exception as exc:
            self.error = str(exc)
            return False
        return True
