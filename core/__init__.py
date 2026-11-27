"""Core library for the decentralized text forum.

No web framework is imported here: identity, events, storage, filtering and
sync are usable from the CLI, tests and the local web server alike.
"""

__version__ = "0.1.0"

KIND_POST = 1
KIND_REPLY = 2
KIND_DELETE = 5
KIND_REPORT = 6
KIND_PROFILE = 7
KIND_FEATURE = 8
KIND_UNFEATURE = 9

ALLOWED_KINDS = frozenset({
    KIND_POST, KIND_REPLY, KIND_DELETE, KIND_REPORT, KIND_PROFILE,
    KIND_FEATURE, KIND_UNFEATURE,
})
