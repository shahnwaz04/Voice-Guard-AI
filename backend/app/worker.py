import argparse
import logging
import signal
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

from app.core.config import WORKER_POLL_INTERVAL
from app.services.jobs import process_one_job

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("voiceguard.worker")


def _run_worker(stop_event: threading.Event, poll_interval: float) -> None:
    worker_id = str(uuid.uuid4())
    while not stop_event.is_set():
        try:
            if process_one_job(worker_id):
                continue
        except Exception:
            logger.exception("Worker loop failed; queued jobs remain recoverable by lease expiry.")
        stop_event.wait(poll_interval)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--poll-interval", type=float, default=WORKER_POLL_INTERVAL)
    args = parser.parse_args()
    if args.concurrency < 1 or args.poll_interval <= 0:
        parser.error("--concurrency and --poll-interval must be positive")

    stop_event = threading.Event()
    signal.signal(signal.SIGTERM, lambda _signum, _frame: stop_event.set())
    signal.signal(signal.SIGINT, lambda _signum, _frame: stop_event.set())
    with ThreadPoolExecutor(max_workers=args.concurrency) as executor:
        futures = [
            executor.submit(_run_worker, stop_event, args.poll_interval)
            for _ in range(args.concurrency)
        ]
        for future in futures:
            future.result()


if __name__ == "__main__":
    main()
