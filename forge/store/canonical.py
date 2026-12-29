"""One canonical JSON form, hash and derived id, shared by every store module."""
import hashlib
import json
import uuid


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def manifest_hash(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _id(request, kind):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"forge:{request}:{kind}"))
