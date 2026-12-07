"""Ensure a camera/encoder cannot outlive a killed Linux service process."""
import ctypes
import os
import signal
import sys

parent = int(sys.argv[1])
if sys.platform.startswith('linux'):
    # Executed in a fresh interpreter, avoiding preexec_fn in a threaded parent.
    ctypes.CDLL(None).prctl(1, signal.SIGINT, 0, 0, 0)  # PR_SET_PDEATHSIG
    if os.getppid() != parent:
        sys.exit(1)
os.execv(sys.argv[2], sys.argv[2:])
