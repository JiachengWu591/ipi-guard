"""Before any test: nothing reaches Hugging Face, and no stored login of this machine is read.

The library reads both variables when it is imported, so they are set here and not in a fixture.
Files that are in its cache already stay usable; a test that needs one skips without it.
"""

import os

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
