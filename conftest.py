import os
import sys

for _p in (os.path.join(os.path.dirname(__file__), "."),):
    sys.path.insert(0, _p)
