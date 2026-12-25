"""
python -m evaluation 入口，转调 cli.main。
"""

from evaluation.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
