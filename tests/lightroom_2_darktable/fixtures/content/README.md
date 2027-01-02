# Content-hash fixtures

Synthetic 64×48 gradient images (RGB), generated once in a development
environment with Pillow; the files are committed so CI needs no image
library. No personal photographs are used.

- `base.jpg` — JPEG quality 85
- `reencoded.jpg` — the same pixels at JPEG quality 40 (different image
  data; must NOT match base.jpg under the content hash)
- `base.png` — the same pixels as PNG (cross-format equality is NOT
  expected under the metadata-stripped byte hash)

Metadata-mutation variants (EXIF/XMP/IPTC insertion, progressive
scans, orientation, ICC) are constructed in-test with stdlib byte
manipulation on top of these files.
