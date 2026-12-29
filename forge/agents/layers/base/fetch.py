#!/usr/bin/python3
"""Used while building only: download one file and refuse it unless it is exactly the expected one."""
import hashlib
import sys
import urllib.request

url, expected, target = sys.argv[1:]
data = urllib.request.urlopen(url, timeout=120).read()
found = hashlib.sha256(data).hexdigest()
if found != expected:
    sys.exit(f'{url} is {found}, expected {expected}')
with open(target, 'wb') as file:
    file.write(data)
