"""Project root, resolved once.

The answer is the same wherever the caller lives: utils/ is one level below the
root.
"""
import os

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
