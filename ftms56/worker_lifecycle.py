"""Let IPC workers finish device disconnects without stalling live socket loops."""
import logging
import subprocess
import threading
import weakref

LOG = logging.getLogger(__name__)
_retiring = weakref.WeakSet()
_lock = threading.Lock()


class GracefulWorker:
    shutdown_grace = 7

    def init_shutdown(self, address, adapter):
        self.device_key = (address.upper(), adapter.upper())
        self._close_thread = None

    @staticmethod
    def is_retiring(address, adapter):
        key = (address.upper(), adapter.upper())
        with _lock:
            return any(w.device_key == key and w._close_thread.is_alive() for w in _retiring)

    def _reap(self):
        try:
            self.process.wait(timeout=self.shutdown_grace)
        except subprocess.TimeoutExpired:
            LOG.error("BLE helper did not finish disconnect within %s seconds; forcing exit. "
                      "Device may require recovery", self.shutdown_grace)
            self.process.kill()
            self.process.wait()

    def close_async(self):
        with _lock:
            if self._close_thread is not None:
                return
            self.sock.close()  # EOF is the worker's graceful-stop request.
            self._close_thread = threading.Thread(target=self._reap,
                name='ftms56-ble-disconnect', daemon=False)
            _retiring.add(self)
            # Non-daemon: normal interpreter exit waits for device cleanup.
            self._close_thread.start()

    def close(self):
        self.close_async()
        self._close_thread.join()
