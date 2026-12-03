from service import settings


def start(cli):
    return settings.choose(cli.timeout)
