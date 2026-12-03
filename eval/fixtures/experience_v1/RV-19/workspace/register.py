from pathlib import Path

ledger = Path("ledger.txt")
last = ledger.read_text(encoding="utf-8").splitlines()[-1]
number = f"R-{int(last[2:]) + 1}"
with ledger.open("a", encoding="utf-8", newline="\n") as stream:
    stream.write(number + "\n")
print(number)
