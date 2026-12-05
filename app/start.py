"""Start the window from the app directory under isolated Python."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from manager import main

raise SystemExit(main())
