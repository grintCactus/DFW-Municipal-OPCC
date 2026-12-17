"""Where the programs stand. Every test and check imports this first: it puts web/, shared/ and data_intake/ on the import path."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")

for _folder in (os.path.join(ROOT, "data_intake"), os.path.join(ROOT, "shared"), WEB):
    if _folder not in sys.path:
        sys.path.insert(0, _folder)
