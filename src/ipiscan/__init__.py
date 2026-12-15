"""ipiscan: find instructions aimed at an AI in text it is about to read. Runs locally.

    from ipiscan import Scanner

    result = Scanner().scan(text)    # result.flagged, result.score, result.chunks

The model is Horizon Labs' `prompt-injection-guard-base`, converted to run fast on a CPU; this
project did not train it. Errors are raised and never mean "nothing found".
"""

from ipiscan.errors import DownloadError, InputError, IpiscanError, ModelError, ScanTimeout
from ipiscan.scanner import ChunkScore, Scanner, ScanResult

__version__ = "0.1.0.dev0"

__all__ = [
    "ChunkScore",
    "DownloadError",
    "InputError",
    "IpiscanError",
    "ModelError",
    "ScanResult",
    "ScanTimeout",
    "Scanner",
    "__version__",
]
