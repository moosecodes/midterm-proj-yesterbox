"""Run the existing worker with an independent liveness heartbeat."""
import argparse
import threading
from api.operations import record_heartbeat
from api.worker import run_forever


def run_monitored_worker(*, mode='tenant', interval=5, heartbeat_interval=15, stop_event=None):
    if mode not in ('tenant', 'legacy') or interval <= 0 or heartbeat_interval <= 0:
        raise ValueError('Invalid worker settings')
    stop = stop_event if stop_event is not None else threading.Event()
    def beat():
        while not stop.is_set():
            try:
                record_heartbeat(mode)
            except Exception:
                # Readiness fails closed if the heartbeat DB stays unavailable.
                pass
            stop.wait(heartbeat_interval)
    thread = threading.Thread(target=beat, daemon=True, name='worker-liveness')
    thread.start()
    try:
        return run_forever(interval=interval, stop_event=stop, owner_mode=mode)
    finally:
        stop.set()
        thread.join(timeout=2)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--mode', choices=['tenant', 'legacy'], default='tenant')
    parser.add_argument('--interval', type=float, default=5)
    parser.add_argument('--heartbeat-interval', type=float, default=15)
    args = parser.parse_args()
    try:
        run_monitored_worker(mode=args.mode, interval=args.interval, heartbeat_interval=args.heartbeat_interval)
    except KeyboardInterrupt:
        print('Worker stopped', flush=True)

if __name__ == '__main__':
    main()
