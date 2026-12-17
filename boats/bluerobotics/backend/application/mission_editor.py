"""Mission editing and action facade, independent of desktop widgets."""

class MissionEditor:
    """Application-level facade shared by the desktop and headless clients."""

    def __init__(self, vehicle):
        self.vehicle = vehicle

    def waypoints_snapshot(self):
        return self.vehicle.waypoints_snapshot()

    def remove_waypoint(self, index):
        self.vehicle.remove_waypoint(index)

    def clear_waypoints(self): self.vehicle.clear_waypoints()
    def load_waypoints(self, path): return self.vehicle.load_waypoints_file(path)
    def save_waypoints(self, path): return self.vehicle.save_waypoints_file(path)

    def replace_waypoints(self, points):
        self.vehicle.replace_waypoints(points)
