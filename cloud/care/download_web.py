"""Download the web app that ohcnetwork/care_fe publishes: download_web.py VERSION [FOLDER].

Without a folder, print the digest of that version.
"""

import hashlib
import io
import json
import sys
import tarfile
from urllib.request import Request, urlopen

IMAGE = "ohcnetwork/care_fe-build"
version = sys.argv[1]
with urlopen(f"https://ghcr.io/token?scope=repository:{IMAGE}:pull", timeout=30) as response:
    headers = {"Authorization": f"Bearer {json.load(response)['token']}"}
manifest = Request(
    f"https://ghcr.io/v2/{IMAGE}/manifests/{version}",
    headers={**headers, "Accept": "application/vnd.oci.image.manifest.v1+json"},
)
with urlopen(manifest, timeout=30) as response:
    digest = json.load(response)["layers"][0]["digest"]
if len(sys.argv) == 2:
    print(digest)
    sys.exit()
request = Request(f"https://ghcr.io/v2/{IMAGE}/blobs/{digest}")
# Not sent on to the storage server that GitHub redirects to
request.add_unredirected_header("Authorization", headers["Authorization"])
with urlopen(request, timeout=300) as response:
    data = response.read()
if digest != f"sha256:{hashlib.sha256(data).hexdigest()}":
    sys.exit("The download is damaged")
with tarfile.open(fileobj=io.BytesIO(data)) as archive:
    archive.extractall(sys.argv[2], filter="data")
