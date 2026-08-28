from __future__ import annotations

import sys
import tempfile

import pytest


def main() -> int:
    base_temp = tempfile.mkdtemp(prefix="llm-gateway-pytest-")
    return pytest.main(["tests", "-q", "-p", "no:cacheprovider", f"--basetemp={base_temp}"])


if __name__ == "__main__":
    sys.exit(main())
