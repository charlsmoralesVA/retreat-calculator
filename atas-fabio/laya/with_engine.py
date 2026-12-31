"""
A data feed belongs to the engine that started it (fabio-live). If the engine dies without stopping it (a crash, a killed
process), the feed leaves too: left behind, it would keep its IB client id busy, and IB would refuse the feed of the
engine that starts next.
"""
import os
import threading
import time


def leave_with_engine(every: float = 0.5) -> None:
    parent = os.getppid()

    def watch():
        while os.getppid() == parent:        # the system hands an orphan to another parent
            time.sleep(every)
        os._exit(0)
    threading.Thread(target=watch, daemon=True).start()
