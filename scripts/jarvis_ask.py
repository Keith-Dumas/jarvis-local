#!/usr/bin/python3 -I
"""Trusted launcher for the sibling scoped client, independent of the caller's directory."""

import os
import sys
from pathlib import Path

client = Path(__file__).resolve().with_name("jarvis_agents.py")
os.execv(sys.executable, [sys.executable, "-I", str(client), "ask", *sys.argv[1:]])
