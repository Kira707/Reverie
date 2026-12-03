from configparser import ConfigParser

config = ConfigParser()
assert config.read("settings.ini")
assert config.getint("export", "timeout") == 45
assert config.getint("import", "timeout") == 20
print("Configuration checks passed")
