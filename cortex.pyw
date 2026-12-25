"""Console-less Windows launcher for Cortex.

Double-click this file (or let ``run.bat`` start it) to open the GUI without a
console window.
"""

from cortex import main

if __name__ == "__main__":
    raise SystemExit(main())
