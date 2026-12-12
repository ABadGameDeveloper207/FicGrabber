"""Stand-in for apsw.

FanFicFare imports apsw at startup (only to read browser-cache databases, a feature
this app doesn't use), and apsw has no Android build. This lets the import succeed.
"""


class VFS:
    pass


class URIFilename:
    pass


def __getattr__(name):
    raise AttributeError("apsw is not available in this build (%s)" % name)
