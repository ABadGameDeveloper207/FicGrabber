"""Stand-in for the optional Brotli decoder.

FanFicFare imports a Brotli module at startup (only used when reading browser caches,
which this app doesn't use). This lets the import succeed.
"""


def decompress(data):
    raise NotImplementedError("Brotli decoding is not available in this build")
