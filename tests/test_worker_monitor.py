import threading
import time
from api import worker_monitor


def test_monitor_stops_and_heartbeats(monkeypatch):
    calls=[]
    def fake_beat(name):
        calls.append(name)
    def fake_worker(*, interval, stop_event, owner_mode):
        assert owner_mode == 'tenant'
        for _ in range(50):
            if calls:
                break
            time.sleep(.005)
        stop_event.set()
    monkeypatch.setattr(worker_monitor, 'record_heartbeat', fake_beat)
    monkeypatch.setattr(worker_monitor, 'run_forever', fake_worker)
    worker_monitor.run_monitored_worker(heartbeat_interval=.01)
    assert calls == ['tenant']
