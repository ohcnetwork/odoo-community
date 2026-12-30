"""Small stand-in for the exact native moves returned by the Odoo HTTP API."""

from unittest.mock import DEFAULT


class FakeReservations:
    def __init__(self):
        self.moves = {}
        self.available = "1000"

    def __call__(self, endpoint, data, **kwargs):
        if endpoint.endswith("/reserve"):
            key = data["event_id"]
            move_id = self.moves.setdefault(key, len(self.moves) + 100)
            return {"event_id": key, "state": "assigned", "move_id": move_id, "available": self.available}
        if endpoint.endswith(("/move", "/release")):
            key = data["event_id"]
            state = "cancel" if endpoint.endswith("/release") else "done"
            return {"event_id": key, "move_id": self.moves.get(key), "state": state}
        return DEFAULT
