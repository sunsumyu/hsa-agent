"""允许直接运行 `python -m tutorial.domain_cases [all|<domain>]`。"""

from .registry import main

if __name__ == "__main__":
    raise SystemExit(main())
