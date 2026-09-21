"""Read the interpreted request without losing the original wire payload."""
def request_view(record):
    request = (record or {}).get("request") or {}
    view = request.get("normalized", request.get("body"))
    return view if isinstance(view, dict) else {}
