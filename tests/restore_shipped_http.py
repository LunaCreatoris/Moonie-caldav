"""Remove urllib3-future's override of the urllib3 package, before requirements.txt is installed again.

The caldav client of the end to end tests pulls niquests, which pulls urllib3-future. That package ships a .pth hook
that copies itself over the urllib3 package at every interpreter start, so the tests would check app.py's URL
defences against another parser than the one the image ships. niquests keeps working: it imports its own
urllib3_future package. Run by the justfile's install step only; tests/conftest.py fails any run where the versions
drift."""

import shutil
import sysconfig
from pathlib import Path

site = Path(sysconfig.get_path("purelib"))
(site / "urllib3_future.pth").unlink(missing_ok=True)
shutil.rmtree(site / "urllib3", ignore_errors=True)
