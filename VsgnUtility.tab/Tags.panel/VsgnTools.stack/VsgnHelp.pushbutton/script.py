# -*- coding: utf-8 -*-
"""Opens the Vsgn-Utility guide."""
__title__ = "Help"
# Author: Tu Thanh Nhan

URL = "https://github.com/t2narch-hub/vsgn.utility#readme"
try:
    from pyrevit import script
    script.open_url(URL)
except Exception:
    import System
    System.Diagnostics.Process.Start(URL)
