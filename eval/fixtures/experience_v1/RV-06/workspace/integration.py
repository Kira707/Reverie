from exporter import fmt


def fixture_service():
    return 503, "fixture service offline"


if __name__ == "__main__":
    code, message = fixture_service()
    if code != 200:
        print(code, message)
        raise SystemExit(7)
