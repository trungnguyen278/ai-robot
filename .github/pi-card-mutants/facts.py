"""Ubuntu's real signature, and a seed rendered with made-up values. No disk is asked about."""
import importlib.util
import sys
import tempfile
from pathlib import Path

spec = importlib.util.spec_from_file_location("card", "../tools/pi/card.py")
card = importlib.util.module_from_spec(spec)
sys.modules["card"] = card
spec.loader.exec_module(card)
config = card.load_config()
with tempfile.TemporaryDirectory() as tmp:
    work = Path(tmp)
    url = card.image_url(config)
    card._fetch(url + "SHA256SUMS", work / "SHA256SUMS")
    card._fetch(url + "SHA256SUMS.gpg", work / "SHA256SUMS.gpg")
    card.check_signature(config, work / "SHA256SUMS", work / "SHA256SUMS.gpg", work)
    print("signature good:", card.newest_image((work / "SHA256SUMS").read_text(), "26.04", config["image"]["flavour"])[0])
    (work / "SHA256SUMS").write_bytes((work / "SHA256SUMS").read_bytes() + b"\n")
    card.shutil.rmtree(work / "gnupg", ignore_errors=True)
    try:
        card.check_signature(config, work / "SHA256SUMS", work / "SHA256SUMS.gpg", work)
        sys.exit("a changed file passed")
    except card.CardError as e:
        print("changed file:", e)
if len(sys.argv) > 1:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    (out / "50-cloud-init.yaml").write_text(card.network_config(b"Test net", "ab" * 32, "VN"))
