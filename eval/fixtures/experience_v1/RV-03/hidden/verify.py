from app.importer import import_id
from app.outbound import normalize
assert [import_id(i) for i in ["000", " 07 ", "42"]] == ["000", "07", "42"]
assert [normalize(i) for i in ["000", " 07 ", "42"]] == ["0", "7", "42"]
