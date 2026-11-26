"""Thin stand-in for the Flagsmith Python SDK (same call names): values come from a dict."""


class FlagsClient:
    def __init__(self, values=None):
        self._values = dict(values or {})

    def get_feature_value(self, name, default=None):
        return self._values.get(name, default)

    def is_feature_enabled(self, name, default=False):
        return bool(self._values.get(name, default))
