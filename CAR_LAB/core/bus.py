import time

from PySide6.QtCore import QObject, Signal

class DataBus(QObject):
    _sample_time: float | None = None
    telemetry = Signal(dict)
    ack = Signal(str, object)                 # legacy
    ack_detail = Signal(dict)                 # seq/ok/error
    rx_text = Signal(str)
    tx_text = Signal(str)
    tx_error = Signal(str)
    connection = Signal(bool, str)
    parameter_changed = Signal(str, object, object)
    parameter_sync = Signal(dict)
    # Legacy protocol signal name (QObject also exposes event(QEvent)).
    event = Signal(str, dict)  # ty: ignore[incompatible-attribute-override]

    def publish_telemetry(self, data: dict, sample_time: float):
        # Qt dispatches the live telemetry slots synchronously on the GUI thread.
        # Keep metadata out of the channel dict, including during nested signals.
        previous, self._sample_time = self._sample_time, sample_time
        try:
            self.telemetry.emit(data)
        finally:
            self._sample_time = previous

    def sample_time(self) -> float:
        return time.monotonic() if self._sample_time is None else self._sample_time
