"""Prints a requirement line with the hash of each wheel that was built here, for `pip install --require-hashes -r`."""
import hashlib
import sys

for name in sys.argv[1:]:
    with open(name, "rb") as wheel:
        print(f"{name} --hash=sha256:{hashlib.sha256(wheel.read()).hexdigest()}")
