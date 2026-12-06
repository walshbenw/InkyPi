import os
import sys

# Plugin code imports as `plugins.<name>...` with src/ on the path, as the app runs it.
SRC = os.path.join(os.path.dirname(__file__), "..", "..", "src")
if SRC not in sys.path:
    sys.path.insert(0, os.path.abspath(SRC))
