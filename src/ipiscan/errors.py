"""Every way a scan can fail. None of them may ever be read as "nothing found".

`ipiscan` raises; it does not return a result it is not sure of. Catch `IpiscanError` to catch
all of them, and treat it as "not scanned".
"""

from __future__ import annotations


class IpiscanError(Exception):
    """The text was not scanned."""


class InputError(IpiscanError):
    """The input is not text this scanner can read."""


class ModelError(IpiscanError):
    """The model is missing, is not the published file, or does not work on this machine."""


class DownloadError(ModelError):
    """The model files could not be fetched."""


class ScanTimeout(IpiscanError):
    """The scan took longer than allowed. The part already scanned is not reported."""
