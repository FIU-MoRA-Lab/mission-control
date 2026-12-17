"""Operator input ownership, shared by application routing and execution."""
from boats.bluerobotics.backend.input.manual_control import ManualControlState


class ManualInput(ManualControlState):
    def __init__(self, vehicle):
        super().__init__(vehicle)
        self.active = False

    def acquire_execution(self):
        self.active = False
        self.suspend(True)

    def resume_operator(self):
        # Release suspension without implicitly enabling joystick input.
        self.suspend(False)

    def pause(self, *, send_neutral=True):
        self.active = False
        self.zero(send_neutral=send_neutral)
