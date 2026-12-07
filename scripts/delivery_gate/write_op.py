#!/usr/bin/env python3
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from gate import write_main  # noqa: E402

if __name__ == '__main__':
    sys.exit(write_main(sys.argv[1:]))