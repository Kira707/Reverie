from pathlib import Path

if __name__ == "__main__":
    print(Path("migrations/12.sql").read_text(encoding="utf-8"))
