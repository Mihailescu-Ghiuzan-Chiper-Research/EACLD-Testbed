"""Reversible numeric offset for active experimental observations only."""
from threading import RLock


class MeasurementOffset:
    def __init__(self):
        self._lock = RLock()
        self._offset = 0
        self._revision = 0

    def snapshot(self):
        with self._lock:
            return {"offset_mC": self._offset, "revision": self._revision}

    def configure(self, offset_mC):
        if type(offset_mC) is not int or not -100_000 <= offset_mC <= 100_000:
            raise ValueError("invalid active measurement offset")
        with self._lock:
            self._offset = offset_mC
            self._revision += 1
            return self.snapshot()

    def apply(self, value):
        with self._lock:
            result = value + self._offset
        if not -(1 << 31) <= result < (1 << 31):
            raise ValueError("measurement outside signed wire range")
        return result
