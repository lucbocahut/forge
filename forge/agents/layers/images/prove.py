#!/usr/bin/python3
"""Find the one changed corner between two pictures, and make a smaller one."""
from PIL import Image, ImageChops

before = Image.new('RGB', (400, 300), 'white')
after = before.copy()
after.paste('black', (380, 280, 400, 300))
assert ImageChops.difference(before, after).getbbox() == (380, 280, 400, 300)
after.resize((200, 150)).save('/work/small.webp')
assert Image.open('/work/small.webp').size == (200, 150)
print('proof-ok')
