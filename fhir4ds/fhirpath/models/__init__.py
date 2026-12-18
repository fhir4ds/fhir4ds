import os
from collections import defaultdict
import json

import pathlib

current_dir = pathlib.Path(__file__).parent.resolve()

models = defaultdict(dict)

dirs = [f for f in os.listdir(current_dir)]

for d in dirs:
    pd = os.path.join(current_dir, d)
    if os.path.isdir(pd):
        for f in os.listdir(pd):
            # Only model JSON files are loaded; skip anything else (notably a
            # `__pycache__` directory, which cannot be opened as a file).
            if not f.endswith(".json"):
                continue
            with open(os.path.join(pd, f)) as fd:
                models[d][f[:-5]] = json.loads(fd.read())
