"""Root test setup.

`import kaggle` authenticates at import time and exits when no credentials are
found, so the Kaggle tests set dummy credentials. The tests mock every API call.
"""

import os

os.environ.setdefault("KAGGLE_USERNAME", "test")
os.environ.setdefault("KAGGLE_KEY", "test")
