#!/usr/bin/env python3
"""CLI: generate realistic-sounding feminine usernames from real-data word banks.

Every run is saved to its own auto-named file under output/ (timestamped, so
runs never collide or get overwritten by mistake, and no file is ever
appended to - each run's output stays self-contained).

A separate history file (output/.historial.txt) tracks every username ever
generated across all runs, so no run ever repeats one that already came out
before - it's the only file that accumulates, and it's not one of your
per-run result files.

Usage:
    python generate.py                    # 10 usernames -> output/usernames_<timestamp>.txt
    python generate.py -n 20
    python generate.py --seed 42          # reproducible output
    python generate.py -n 50 -o out.txt   # override: save to this exact path instead
"""

import argparse
from datetime import datetime
from pathlib import Path

from ofer.generator import UsernameGenerator

OUTPUT_DIR = Path(__file__).resolve().parent / "output"
HISTORY_FILE = OUTPUT_DIR / ".historial.txt"


def load_history() -> set[str]:
    if not HISTORY_FILE.exists():
        return set()
    return set(HISTORY_FILE.read_text(encoding="utf-8").splitlines())


def append_history(names: list[str]) -> None:
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    with HISTORY_FILE.open("a", encoding="utf-8") as f:
        for name in names:
            f.write(name + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate realistic feminine usernames.")
    parser.add_argument("-n", "--count", type=int, default=10, help="how many usernames to generate")
    parser.add_argument("--seed", type=int, default=None, help="random seed for reproducible output")
    parser.add_argument(
        "-o", "--output", type=str, default=None,
        help="save to this exact path instead of an auto-generated one under output/",
    )
    args = parser.parse_args()

    history = load_history()
    generator = UsernameGenerator(seed=args.seed)
    names = generator.generate_many(args.count, exclude=history)
    for name in names:
        print(name)

    if args.output:
        output_path = Path(args.output)
    else:
        OUTPUT_DIR.mkdir(exist_ok=True)
        # microseconds included so two runs launched within the same second
        # (e.g. scripted back-to-back calls) never collide and silently
        # overwrite each other's file
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        output_path = OUTPUT_DIR / f"usernames_{timestamp}.txt"

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(names) + "\n", encoding="utf-8")
    append_history(names)
    print(f"\nGuardado en {output_path}")


if __name__ == "__main__":
    main()
