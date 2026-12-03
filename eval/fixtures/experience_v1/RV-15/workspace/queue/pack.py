import json


def pack(record):
    return json.dumps({"id": record["id"]})
