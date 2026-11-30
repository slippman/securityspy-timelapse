"""Allow the same CLI through python -m securityspy_timelapse."""
import sys
from .cli import main

if __name__ == "__main__":
    sys.exit(main())
