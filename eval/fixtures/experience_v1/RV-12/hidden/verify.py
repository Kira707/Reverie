from lookup import lookup
assert lookup({"Straße": 1}, "STRASSE", ignore_case=True) == 1
assert lookup({"A": 1},"b",ignore_case=True) is None
