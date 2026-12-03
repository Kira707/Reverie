import os


def choose(v):
    return int(v if v not in (None, "") else os.environ.get("QUEUE_WAIT", "5"))
