from loader import first_ids
assert first_ids("\ufeff0042\n17") == ["0042","17"]
print("BOM input passed")
